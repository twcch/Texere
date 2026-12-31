"""前情摘要服務：預扣→呼叫→結算，正文指紋衝突或失敗一律退款；並提供生成脈絡。"""
from contextlib import closing

from django.db import transaction
from django.db.models import F

from audit.ai_log import start_call
from audit.models import ActivityLog, AiCallLog
from audit.services import log_event
from core.texts import site_text

from . import services
from .llm.recaps import parse_recap, recap_messages
from .models import Chapter
from .recap_models import ChapterRecap, ContentFingerprint, content_fingerprint
from .utils import count_chars

RECAP_ESTIMATE_CHARS = 1_200
RECAP_MAX_TOKENS = 2_048
# 注入章節生成脈絡的摘要總長與狀態長度；超過時先放棄最舊的摘要。
RECAP_CONTEXT_LIMIT = 6_000
RECAP_STATE_CONTEXT_LIMIT = 2_500


class RecapError(Exception):
    """可向作者說明的失敗；code 對應 recap.error_<code> 文案。"""

    def __init__(self, code, status=409, detail=""):
        self.code = code
        self.status = status
        self.detail = detail
        super().__init__(code)

    def message(self) -> str:
        return site_text(f"recap.error_{self.code}", detail=self.detail)


def recap_estimate_for(model) -> int:
    """摘要的預扣上限：依模型費率按固定字數估價，與其他後處理一致。"""
    return model.estimate_cost(RECAP_ESTIMATE_CHARS)


def _current_previous_recaps(book, chapter):
    """在資料庫比對指紋，不把前面各章的完整正文載入 Python。"""
    return ChapterRecap.objects.filter(
        chapter__book=book, chapter__order__lt=chapter.order, chapter__status=Chapter.Status.DONE,
        source_fingerprint=ContentFingerprint(F("chapter__content")),
    ).order_by("-chapter__order")


def previous_state(book, chapter) -> str:
    """前一份故事狀態：章序在本章之前、最近一章有摘要者。"""
    recap = _current_previous_recaps(book, chapter).only("state").first()
    return recap.state[:RECAP_STATE_CONTEXT_LIMIT] if recap else ""


def recap_context(book, chapter) -> str:
    """生成新章時帶進去的前情：之前各章摘要（預算內、最近優先）與最新一份故事狀態。"""
    rows = (
        _current_previous_recaps(book, chapter).select_related("chapter")
        .only("summary", "state", "chapter__order", "chapter__title")
    )
    blocks, used, latest = [], 0, None
    with closing(rows.iterator(chunk_size=16)) as recaps:
        for recap in recaps:  # 由新到舊收，預算用完就停止讀取；最新一章一定在
            block = f"{recap.chapter.prompt_no}〈{recap.chapter.title}〉：{recap.summary.strip()}"
            if blocks and used + len(block) > RECAP_CONTEXT_LIMIT:
                break
            if latest is None:
                latest = recap
            block = block[:RECAP_CONTEXT_LIMIT]
            blocks.append(block)
            used += len(block)
    if latest is None:
        return ""
    blocks.reverse()
    lines = ["前情摘要（已完成章節實際發生的事，之後的章節必須延續，不可重演或推翻）：\n" + "\n".join(blocks)]
    if latest.state.strip():
        lines.append(
            f"目前故事狀態（截至{latest.chapter.prompt_no}）：\n{latest.state.strip()[:RECAP_STATE_CONTEXT_LIMIT]}"
        )
    return "\n\n".join(lines)


class _RecapJob:
    """一次摘要：為哪一章、用哪個模型、預扣了多少。"""

    def __init__(self, request, user, book, chapter, model, estimate: int):
        self.request = request
        self.user = user
        self.book = book
        self.chapter = chapter
        self.model = model
        self.estimate = estimate

    def summarize(self, config, ai_record) -> ChapterRecap:
        """呼叫模型並保存摘要；摘要與帳本一起提交。"""
        book, chapter, model = self.book, self.chapter, self.model
        fingerprint = content_fingerprint(chapter.content)
        raw = services.complete_chat(
            model.openrouter_id, recap_messages(book, chapter, previous_state(book, chapter)), config,
            max_tokens=min(config.llm_max_tokens, RECAP_MAX_TOKENS), record=ai_record,
            response_format=services.JSON_OBJECT_FORMAT,
        )
        parsed = parse_recap(raw, record=ai_record)
        cost = min(model.cost_for_chars(count_chars(parsed["summary"] + parsed["state"])), self.estimate)
        # 模型回來後才開交易：等待模型期間不持有鎖；指紋不同表示正文已改，摘要會對不上。
        with transaction.atomic():
            locked = Chapter.objects.select_for_update().get(pk=chapter.pk)
            if locked.status != Chapter.Status.DONE or content_fingerprint(locked.content) != fingerprint:
                raise RecapError("recap_conflict")
            recap, _ = ChapterRecap.objects.update_or_create(
                chapter=locked,
                defaults={
                    "summary": parsed["summary"], "state": parsed["state"],
                    "source_fingerprint": fingerprint, "source_word_count": locked.word_count,
                    "model_used": model, "model_name": model.name, "charged_credits": cost,
                },
            )
            self.user.settle_credits(
                self.estimate, cost, site_text("tx.recap", no=chapter.display_no, title=chapter.title), model.name,
            )
        return recap

    def refund(self) -> None:
        if self.estimate:
            self.user.settle_credits(self.estimate, 0, "")

    def log_failure(self, reason: str, **details) -> None:
        self.log(succeeded=False, reason=reason, **details, estimated_credits=self.estimate, charged_credits=0)

    def log(self, *, succeeded: bool, **details) -> None:
        chapter = self.chapter
        log_event(
            request=self.request, actor=self.user, source=ActivityLog.Source.API, category=ActivityLog.Category.AI,
            action="ai.chapter_recap_updated" if succeeded else "ai.chapter_recap_failed",
            description="已更新章節前情摘要" if succeeded else "章節前情摘要更新失敗",
            succeeded=succeeded, target_type="chapter", target_id=chapter.pk, target_repr=f"章節 #{chapter.pk}",
            details={"book_id": self.book.pk, "model_id": self.model.pk, **details},
        )


def _held_estimate(user, chapter, model, reserved: int | None) -> int:
    """這一次摘要的預扣額度：呼叫端已預扣就沿用，否則在這裡預扣。

    章節不是完成稿時不呼叫模型，呼叫端替這一次預扣的額度也在這裡退回。
    """
    estimate = reserved if reserved is not None else recap_estimate_for(model)
    if chapter.status != Chapter.Status.DONE or not chapter.content.strip():
        if reserved:
            user.settle_credits(reserved, 0, "")
        raise RecapError("recap_unavailable")
    if reserved is None:
        # 預扣後會重讀餘額；重讀失敗時必須連同扣款回滾，不能留下未開始呼叫的預扣。
        with transaction.atomic():
            if not user.reserve_credits(estimate):
                raise RecapError("insufficient_credits", 402)
    return estimate


def generate_recap(*, request, user, book, chapter, model, config, reserved=None) -> ChapterRecap:
    """為一個完成章節產生（或更新）前情摘要。

    reserved 為 None 時自行預扣；呼叫端（章節生成）已一併預扣時傳入該額度，這裡只結算。
    任何失敗都把預扣退回；模型回來後若正文已被改過，不保存也不收費。
    """
    if chapter.book_id != book.pk or book.owner_id != user.pk:
        raise ValueError("前情摘要只能由作品作者為自己作品的章節產生。")
    job = _RecapJob(request, user, book, chapter, model, _held_estimate(user, chapter, model, reserved))
    ai_record = start_call(
        request=request, actor=user, purpose=AiCallLog.Purpose.CHAPTER_RECAP, model=model,
        target_type="chapter", target_id=chapter.pk,
        target_repr=f"章節 #{chapter.pk} {chapter.display_no}〈{chapter.title}〉的前情摘要",
        estimated_credits=job.estimate,
    )
    try:
        recap = job.summarize(config, ai_record)
    except RecapError as exc:
        job.refund()
        ai_record.finish(
            status=AiCallLog.Status.FAILED, charged_credits=0, error_type="RecapConflict", error_message=str(exc),
        )
        job.log_failure(exc.code)
        raise
    except services.LlmError as exc:
        job.refund()
        ai_record.failed(exc, charged_credits=0)
        job.log_failure("llm_error", error_type=type(exc).__name__)
        raise RecapError("llm_error", 502, detail=services.llm_error_message(exc)) from exc
    except Exception as exc:
        job.refund()
        ai_record.failed(exc, charged_credits=0)
        job.log_failure("unexpected_error", error_type=type(exc).__name__)
        raise RecapError("recap_failed", 503) from exc

    cost = recap.charged_credits
    ai_record.finish(
        status=AiCallLog.Status.SUCCEEDED, charged_credits=cost,
        meta={"summary_chars": len(recap.summary), "state_chars": len(recap.state)},
    )
    job.log(succeeded=True, estimated_credits=job.estimate, charged_credits=cost, balance_after=user.credits)
    return recap
