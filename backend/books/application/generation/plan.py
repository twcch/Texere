"""一次章節生成的計畫：哪一種寫法、哪個模型、目標篇幅、預扣多少，以及交給模型的指示。"""
from dataclasses import dataclass

from django.db.models import prefetch_related_objects

from audit.models import AiCallLog
from core.api import json_body
from core.models import SiteConfiguration
from core.texts import site_text

from ... import services
from ...age_access import genre_is_restricted
from ...llm.beats import BeatSegment, beat_segment_plan
from ...models import Book, Chapter, LlmModel
from ...recaps import recap_estimate_for
from ...utils import MAX_EXTRA_PROMPT_CHARS, expansion_target_chars, suggest_model_for
from ..character_notes import CHARACTER_AI_NOTES_ESTIMATE_CHARS


class GenerationRejected(Exception):
    """這一章現在不能生成；code、message 與 status 就是 API 要回的錯誤。"""

    def __init__(self, code: str, message: str, status: int = 400, **extra):
        super().__init__(code)
        self.code = code
        self.message = message
        self.status = status
        self.extra = extra


class GenerationMode:
    """「重新生成」的一種寫法；name 會寫進稽核與 AI 記錄。"""

    name: str
    purpose: str
    # 串流正常結束但篇幅不足時，要不要帶著全文請模型接著寫。
    continues_when_short = False

    def check(self, chapter: Chapter) -> None:
        """這一章不適用這種寫法時擲出 GenerationRejected。"""

    def target_chars(self, config: SiteConfiguration, chapter: Chapter) -> int:
        raise NotImplementedError

    def messages(self, plan: "GenerationPlan", sources=None) -> list[dict]:
        raise NotImplementedError


class Rewrite(GenerationMode):
    """重寫本章：照提示整章重寫。"""

    name = "rewrite"
    purpose = AiCallLog.Purpose.CHAPTER_GENERATION
    continues_when_short = True

    def target_chars(self, config, chapter):
        return config.default_chapter_chars

    def messages(self, plan, sources=None):
        return services.generation_messages(
            plan.book, plan.chapter, plan.target_chars, plan.extra_prompt,
            character_blocks=plan.character_blocks, sources=sources,
        )


class Expand(GenerationMode):
    """延伸加長：保留現有脈絡，把整章擴寫加長。"""

    name = "expand"
    purpose = AiCallLog.Purpose.CHAPTER_EXPANSION

    def check(self, chapter):
        if not chapter.content.strip():
            raise GenerationRejected("expand_empty", site_text("errors.expand_empty"))

    def target_chars(self, config, chapter):
        return expansion_target_chars(config.default_chapter_chars, chapter.content)

    def messages(self, plan, sources=None):
        return services.expansion_messages(
            plan.book, plan.chapter, plan.target_chars, plan.extra_prompt,
            character_blocks=plan.character_blocks, sources=sources,
        )


def mode_for(requested) -> GenerationMode:
    """只有明說 expand 才是延伸加長；其他值一律當成重寫本章。"""
    return Expand() if requested == Expand.name else Rewrite()


@dataclass(frozen=True)
class Estimates:
    """預扣的三個部分；正文、角色註記與前情摘要之後各自結算。"""

    chapter: int
    notes: int = 0
    recap: int = 0

    @property
    def total(self) -> int:
        return self.chapter + self.notes + self.recap


@dataclass(frozen=True)
class BeatPlan:
    """依節拍分段生成時各段要寫的節拍；沒有分段時 segments 是空的。"""

    label: str = ""
    segments: tuple[BeatSegment, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.segments)

    def __len__(self) -> int:
        return len(self.segments)

    def segment(self, index: int) -> BeatSegment:
        """第 index 段，從 1 起算。"""
        return self.segments[index - 1]

    def record_label(self, index: int) -> str:
        """AI 記錄標題後面的段號與拍號。"""
        segment = self.segment(index)
        return f"（分段 {index}/{len(self)}，第 {segment.start}–{segment.end} 拍）"

    def record_meta(self, index: int) -> dict:
        segment = self.segment(index)
        return {
            "beat_segment": index, "beat_segments": len(self),
            "beat_start": segment.start, "beat_end": segment.end, "segment_target_chars": segment.chars,
        }


@dataclass(frozen=True)
class WritingBrief:
    """交給模型的指示：第一輪的訊息，以及節拍夠多時的分段。"""

    messages: list[dict]
    beats: BeatPlan


@dataclass(frozen=True)
class GenerationPlan:
    chapter: Chapter
    # 請求一開始讀到的作品。章節寫回後會從資料庫重讀，作品不跟著重讀：
    # 稽核、角色註記與前情摘要從頭到尾用同一份。
    book: Book
    model: LlmModel
    config: SiteConfiguration
    mode: GenerationMode
    target_chars: int
    # 重新生成前跳出的視窗可以當場追加要求；只影響這一次，不寫回本章提示。
    extra_prompt: str
    # （角色, 送進提示的那段設定）；生成後只檢查這些模型真正看過的角色。
    character_blocks: list[tuple]
    estimates: Estimates
    adult: bool

    @property
    def characters(self) -> list:
        return [character for character, _ in self.character_blocks]

    def audit_details(self) -> dict:
        """每一筆生成稽核都帶的作品、模型與預扣。"""
        return {
            "book_id": self.book.pk,
            "model_id": self.model.pk,
            "estimated_credits": self.estimates.total,
            "chapter_estimated_credits": self.estimates.chapter,
            "character_ai_notes_estimated_credits": self.estimates.notes,
        }

    def brief(self, *, sources=None) -> WritingBrief:
        messages = self.mode.messages(self, sources=sources)
        # 重寫本章且本章提示有夠多「節拍」時，依節拍分段生成（每段一次呼叫），取代未達字數的自動續寫。
        label, segments = beat_segment_plan(
            self.chapter.prompt_details.all(), self.mode.name, self.target_chars,
        ) or ("", [])
        return WritingBrief(messages, BeatPlan(label, tuple(segments)))


def plan_generation(request, chapter: Chapter, *, preview=False) -> GenerationPlan:
    """依請求內容決定這一次怎麼寫、預扣多少；不能生成時擲出 GenerationRejected。"""
    book = chapter.book
    adult = genre_is_restricted(book.genre)
    config = SiteConfiguration.get()
    model = suggest_model_for(book)
    if model is None:
        raise GenerationRejected("no_model", site_text("errors.no_model"))
    if not preview and not config.openrouter_api_key:
        raise GenerationRejected("no_api_key", site_text("errors.no_api_key"))
    # 有模型也有金鑰才讀請求本文。
    data = json_body(request)
    mode = mode_for(data.get("mode"))
    mode.check(chapter)
    target_chars = mode.target_chars(config, chapter)
    # 角色篩選、前情排序、正文提示及分段計畫共用同一份章節細項。
    prefetch_related_objects([chapter], "prompt_details")
    # 後處理也是一次模型呼叫：先保留本次實際參考的角色與作者支付的額度，
    # 不在正文交付後才追加一筆未告知或沒有足夠餘額的費用。
    character_blocks = services.generation_character_blocks(book, chapter)
    estimates = Estimates(
        chapter=model.estimate_cost(target_chars),
        notes=model.estimate_cost(CHARACTER_AI_NOTES_ESTIMATE_CHARS) if character_blocks else 0,
        # 作者開啟「生成後自動更新前情摘要」時，摘要也是一次模型呼叫，額度與正文一併預扣。
        recap=recap_estimate_for(model) if book.auto_recap else 0,
    )
    return GenerationPlan(
        chapter=chapter, book=book, model=model, config=config, mode=mode, target_chars=target_chars,
        extra_prompt=str(data.get("extra_prompt", ""))[:MAX_EXTRA_PROMPT_CHARS],
        character_blocks=character_blocks, estimates=estimates, adult=adult,
    )
