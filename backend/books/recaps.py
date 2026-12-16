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
    recap = (
        _current_previous_recaps(book, chapter).only("state").first()
    )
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


def _recap_event(request, user, book, chapter, model, *, succeeded, details):
    log_event(
        request=request, actor=user, source=ActivityLog.Source.API, category=ActivityLog.Category.AI,
        action="ai.chapter_recap_updated" if succeeded else "ai.chapter_recap_failed",
        description="已更新章節前情摘要" if succeeded else "章節前情摘要更新失敗",
        succeeded=succeeded, target_type="chapter", target_id=chapter.pk, target_repr=f"章節 #{chapter.pk}",
        details={"book_id": book.pk, "model_id": model.pk, **details},
    )


def generate_recap(*, request, user, book, chapter, model, config, reserved=None):
    """為一個完成章節產生（或更新）前情摘要。

    reserved 為 None 時自行預扣；呼叫端（章節生成）已一併預扣時傳入該額度，這裡只結算。
    任何失敗都把預扣退回；模型回來後若正文已被改過，不保存也不收費。
    """
    if chapter.book_id != book.pk or book.owner_id != user.pk:
        raise ValueError("前情摘要只能由作品作者為自己作品的章節產生。")
    estimate = reserved if reserved is not None else recap_estimate_for(model)

    def refund():
        if estimate:
            user.settle_credits(estimate, 0, "")

    if chapter.status != Chapter.Status.DONE or not chapter.content.strip():
        if reserved is not None:
            refund()
        raise RecapError("recap_unavailable")
    if reserved is None:
        # 預扣後會重讀餘額；重讀失敗時必須連同扣款回滾，不能留下未開始呼叫的預扣。
        with transaction.atomic():
            if not user.reserve_credits(estimate):
                raise RecapError("insufficient_credits", 402)

    fingerprint = content_fingerprint(chapter.content)
    ai_record = start_call(
        request=request, actor=user, purpose=AiCallLog.Purpose.CHAPTER_RECAP, model=model,
        target_type="chapter", target_id=chapter.pk,
        target_repr=f"章節 #{chapter.pk} {chapter.display_no}〈{chapter.title}〉的前情摘要",
        estimated_credits=estimate,
    )
    try:
        raw = services.complete_chat(
            model.openrouter_id, recap_messages(book, chapter, previous_state(book, chapter)), config,
            max_tokens=min(config.llm_max_tokens, RECAP_MAX_TOKENS), record=ai_record,
            response_format=services.JSON_OBJECT_FORMAT,
        )
        parsed = parse_recap(raw, record=ai_record)
        cost = min(model.cost_for_chars(count_chars(parsed["summary"] + parsed["state"])), estimate)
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
            user.settle_credits(
                estimate, cost, site_text("tx.recap", no=chapter.display_no, title=chapter.title), model.name,
            )
    except RecapError as exc:
        refund()
        ai_record.finish(
            status=AiCallLog.Status.FAILED, charged_credits=0, error_type="RecapConflict", error_message=str(exc),
        )
        _recap_event(request, user, book, chapter, model, succeeded=False,
                     details={"reason": exc.code, "estimated_credits": estimate, "charged_credits": 0})
        raise
    except services.LlmError as exc:
        refund()
        ai_record.failed(exc, charged_credits=0)
        _recap_event(request, user, book, chapter, model, succeeded=False,
                     details={"reason": "llm_error", "error_type": type(exc).__name__,
                              "estimated_credits": estimate, "charged_credits": 0})
        raise RecapError("llm_error", 502, detail=services.llm_error_message(exc)) from exc
    except Exception as exc:
        refund()
        ai_record.failed(exc, charged_credits=0)
        _recap_event(request, user, book, chapter, model, succeeded=False,
                     details={"reason": "unexpected_error", "error_type": type(exc).__name__,
                              "estimated_credits": estimate, "charged_credits": 0})
        raise RecapError("recap_failed", 503) from exc

    ai_record.finish(
        status=AiCallLog.Status.SUCCEEDED, charged_credits=cost,
        meta={"summary_chars": len(parsed["summary"]), "state_chars": len(parsed["state"])},
    )
    _recap_event(request, user, book, chapter, model, succeeded=True,
                 details={"estimated_credits": estimate, "charged_credits": cost, "balance_after": user.credits})
    return recap
