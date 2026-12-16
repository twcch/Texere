"""章節 SSE 生成：原子搶佔、預扣、恢復舊稿與斷線結算。"""
import logging
from uuid import uuid4

from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, transaction
from django.utils import timezone
from django.views.decorators.http import require_POST

from audit.ai_log import start_call
from audit.models import ActivityLog, AiCallLog
from audit.services import log_event, set_audit_context
from core.api import api_error, json_body
from core.concurrency import SlotUnavailable, acquire_generation_slot, busy_response
from core.models import SiteConfiguration
from core.streaming import event_stream_response
from core.streaming import sse_event as sse
from core.texts import site_text

from .. import services
from ..application.character_notes import (
    CHARACTER_AI_NOTES_ESTIMATE_CHARS,
    _update_character_ai_notes,
)
from ..llm.beats import beat_segment_plan, segment_instruction
from ..llm.repetition import RepetitionGuard, kept_before_loop
from ..models import Chapter, LlmModel
from ..recaps import RecapError, generate_recap, recap_estimate_for
from ..revision_models import ChapterRevision
from ..revisions import (
    RevisionConflict,
    RevisionStorageError,
    save_revision,
    write_generated_chapter,
)
from ..utils import (
    MAX_EXTRA_PROMPT_CHARS,
    active_models,
    count_chars,
    expansion_target_chars,
    own_chapter,
)
from .common import _busy

logger = logging.getLogger(__name__)

# 未達字數自動續寫（只用於「重寫本章」，延伸加長不續寫）：模型常在目標篇幅一半左右就自己收尾。
# 串流正常結束且正文不到目標的這個比例時，帶著目前全文請模型接著寫。
CONTINUATION_THRESHOLD = 0.8
# 最多續寫幾輪；每一輪都是一次獨立計入 AI 呼叫記錄的模型呼叫。
CONTINUATION_MAX_ROUNDS = 2
# 某一輪新增不到這麼多字（不算空白）就不再續寫：模型已經寫不出新東西了。
CONTINUATION_MIN_ADDED_CHARS = 200
# 模型認為本章已寫到結束點時的固定回覆；以它開頭的整輪回應丟棄、不推給前端。
CONTINUATION_DONE_SENTINEL = "（本章已完）"
CONTINUATION_PROMPT = (
    "上面是你寫到一半的本章正文（目前約 {written} 字，本章至少 {target} 字）。"
    "請從最後一句之後直接接著寫：不重複已寫的內容、不重新開頭、不用摘要句跳過，"
    "照本章提示把還沒寫到的部分逐步演出，寫到本章的結束點為止；只輸出接續的正文。"
    "如果本章的結束點已經寫到，只回覆「{sentinel}」。"
)
# 哨兵的寬鬆寫法：半形括號或漏掉括號也算。
_SENTINEL_FORMS = (CONTINUATION_DONE_SENTINEL, CONTINUATION_DONE_SENTINEL.strip("（）"))
# 前文停在這些字元上時，續寫的開頭另起一段，段落才不會黏在一起。
_SENTENCE_ENDINGS = "。！？!?…」』”’）)】～—"


def _sentinel_state(buffer: str) -> str:
    """續寫回應開頭的判斷：``done`` 是哨兵、``pending`` 還看不出來、``text`` 是正文。"""
    head = buffer.lstrip().replace("(", "（").replace(")", "）")
    if any(head.startswith(form) for form in _SENTINEL_FORMS):
        return "done"
    if any(form.startswith(head) for form in _SENTINEL_FORMS):
        return "pending"
    return "text"


def _continuation_seam(previous: str, head: str) -> str:
    """把續寫回應的開頭接到前文後面；回傳實際要推給前端的第一段文字。

    正文段落以空行分隔：前文已停在換行上就補足成一個空行；前文停在句尾或模型自己
    以換行開頭時另起一段；前文停在句子中間（少見）才直接接上。
    """
    body = head.lstrip()
    stripped = previous.rstrip()
    if not stripped:
        return body
    newlines = previous[len(stripped):].count("\n")
    if newlines:
        return "\n" * max(0, 2 - newlines) + body
    if "\n" in head[: len(head) - len(body)] or stripped[-1] in _SENTENCE_ENDINGS:
        return "\n\n" + body
    return body


def _surviving_model(model):
    """串流途中後台刪掉模型時，還原與保存改記「未記錄」，不能寫入已不存在的外鍵。

    搶佔後的寫入要等串流結束才發生；那段時間模型可能已被刪除。只有還原與保存失敗的路徑
    會用到（成功路徑重新讀取章節，拿到的已是資料庫清空後的值），所以多一次主鍵查詢不影響正常生成。
    """
    return LlmModel.objects.filter(pk=model.pk).first() if model is not None else None


def _auto_recap(request, user, book, chapter, model, config, reserved):
    """正文已結算後的前情摘要：失敗只退回摘要預扣並回警示，正文與正文費用不受影響。"""
    fresh = Chapter.objects.filter(pk=chapter.pk).first()
    if fresh is None:
        user.settle_credits(reserved, 0, "")
        return 0, site_text("studio.recap_warning")
    try:
        recap = generate_recap(
            request=request, user=user, book=book, chapter=fresh, model=model, config=config, reserved=reserved,
        )
    except RecapError:
        # generate_recap 已退回預扣並記錄失敗。
        return 0, site_text("studio.recap_warning")
    return recap.charged_credits, ""


class _GenerationStream:
    """持有生成權、預扣與並行名額；尚未 next() 的 generator.close() 不會執行 finally。"""

    def __init__(self, events, abandon, release_slot=None):
        self._events = events
        self._abandon = abandon
        self._release_slot = release_slot or (lambda: None)
        self._started = False
        self._closed = False

    def __iter__(self):
        return self

    def __next__(self):
        if self._closed:
            raise StopIteration
        self._started = True
        try:
            return next(self._events)
        except StopIteration:
            # 正常收尾也要放掉名額；Django 之後再 close() 時 release 是冪等的。
            self._release_slot()
            raise

    def close(self):
        if self._closed:
            return
        self._closed = True
        try:
            if not self._started:
                self._abandon()
            self._events.close()
        finally:
            self._release_slot()


@login_required
@require_POST
def generations(request, book_id, chapter_id):
    """POST：生成本章。成功時回 text/event-stream 逐段串流，失敗時回 JSON 錯誤。"""
    chapter = own_chapter(request, book_id, chapter_id)
    book = chapter.book
    config = SiteConfiguration.get()
    model = book.default_model if (book.default_model and book.default_model.is_active) else active_models().first()
    if model is None:
        return api_error("no_model", site_text("errors.no_model"), 400)
    if not config.openrouter_api_key:
        return api_error("no_api_key", site_text("errors.no_api_key"), 400)
    data = json_body(request)
    # 兩種模式：rewrite 照提示整章重寫；expand 保留現有脈絡、把整章擴寫加長
    mode = "expand" if data.get("mode") == "expand" else "rewrite"
    if mode == "expand" and not chapter.content.strip():
        return api_error("expand_empty", site_text("errors.expand_empty"), 400)
    target_chars = (
        expansion_target_chars(config.default_chapter_chars, chapter.content)
        if mode == "expand"
        else config.default_chapter_chars
    )
    estimate = model.estimate_cost(target_chars)
    # 後處理也是一次模型呼叫：先保留本次實際參考的角色與作者支付的額度，
    # 不在正文交付後才追加一筆未告知或沒有足夠餘額的費用。
    characters = services.chapter_characters(book, chapter)
    notes_estimate = model.estimate_cost(CHARACTER_AI_NOTES_ESTIMATE_CHARS) if characters else 0
    # 作者開啟「生成後自動更新前情摘要」時，摘要也是一次模型呼叫，額度與正文一併預扣。
    recap_estimate = recap_estimate_for(model) if book.auto_recap else 0
    total_estimate = estimate + notes_estimate + recap_estimate
    set_audit_context(
        request,
        target_type="chapter",
        target_id=chapter.pk,
        target_repr=f"章節 #{chapter.pk}",
        details={
            "book_id": book.pk,
            "model_id": model.pk,
            "estimated_credits": total_estimate,
            "chapter_estimated_credits": estimate,
            "character_ai_notes_estimated_credits": notes_estimate,
            "recap_estimated_credits": recap_estimate,
            "is_regeneration": chapter.status == Chapter.Status.DONE,
            "mode": mode,
        },
    )

    # 生成前先記住原狀態：失敗時「已完成的章節」完整還原，不讓重新生成毀掉舊稿。
    original = {
        "content": chapter.content,
        "word_count": chapter.word_count,
        "status": chapter.status,
        "model_used": chapter.model_used,
    }
    # 重新生成前跳出的視窗可以當場追加要求；只影響這一次，不寫回本章提示
    extra_prompt = str(data.get("extra_prompt", ""))[:MAX_EXTRA_PROMPT_CHARS]
    if mode == "expand":
        messages = services.expansion_messages(book, chapter, target_chars, extra_prompt)
    else:
        messages = services.generation_messages(book, chapter, target_chars, extra_prompt)
    # 重寫本章且本章提示有夠多「節拍」時，依節拍分段生成（每段一次呼叫），取代未達字數的自動續寫。
    beat_label, beat_segments = beat_segment_plan(chapter.prompt_details.all(), mode, target_chars) or ("", [])

    # 名額滿時不能改動章節、版本或預扣；先取得名額，再搶佔生成權。
    try:
        release_slot = acquire_generation_slot(request.user.pk)
    except SlotUnavailable as exc:
        return busy_response(exc)

    # 原子搶佔生成權：同章併發只有一個請求能把狀態改成「生成中」，其餘 409。
    claim_token = str(uuid4())
    try:
        with transaction.atomic():
            claimed = (
                Chapter.objects.filter(pk=chapter.pk, updated_at=chapter.updated_at)
                .exclude(status=Chapter.Status.GENERATING)
                .update(
                    status=Chapter.Status.GENERATING,
                    prior_status=original["status"],
                    generation_token=claim_token,
                    model_used=model,
                    updated_at=timezone.now(),
                )
            )
            if claimed:
                # 搶佔與保存原稿一起提交；任何版本寫入失敗都不啟動模型或預扣。
                save_revision(chapter, ChapterRevision.Source.AI)
    except RevisionStorageError:
        release_slot()
        return api_error("revision_failed", site_text("revision.failed"), 503)
    except Exception:
        release_slot()
        raise
    if not claimed:
        release_slot()
        return _busy()

    def release_claim():
        """把章節放回搶佔前的樣子。

        還沒開始串流就出事（餘額不足、金鑰失效）時用；狀態與模型都要還原——
        搶佔時已經順手把 model_used 換成這一次選的那顆了。
        """
        # 搶佔時已把 model_used 換成本次選的模型，沒生成就要一併還原
        Chapter.objects.filter(
            pk=chapter.pk, status=Chapter.Status.GENERATING, generation_token=claim_token,
        ).update(
            status=original["status"],
            model_used=_surviving_model(original["model_used"]),
            generation_token="",
            updated_at=timezone.now(),
        )

    # 預扣與餘額重讀一起提交；資料庫失敗時不能留下扣款或佔住名額。
    try:
        with transaction.atomic():
            reserved = request.user.reserve_credits(total_estimate)
    except Exception:
        try:
            release_claim()
        finally:
            release_slot()
        raise

    # 原子預扣預估費用，結算時多退少補：併發請求無法超過餘額刷點。
    if not reserved:
        release_slot()
        release_claim()
        return api_error(
            "insufficient_credits", site_text("dialog.insufficient_title"), 402,
            balance=request.user.credits,
        )

    user = request.user

    def segment_repr(index: int) -> str:
        """分段生成時 AI 記錄標題後面的段號與拍號。"""
        segment = beat_segments[index - 1]
        return f"（分段 {index}/{len(beat_segments)}，第 {segment.start}–{segment.end} 拍）"

    def segment_meta(index: int) -> dict:
        segment = beat_segments[index - 1]
        return {
            "beat_segment": index, "beat_segments": len(beat_segments),
            "beat_start": segment.start, "beat_end": segment.end, "segment_target_chars": segment.chars,
        }

    ai_record = start_call(
        request=request,
        actor=user,
        purpose=(
            AiCallLog.Purpose.CHAPTER_EXPANSION if mode == "expand"
            else AiCallLog.Purpose.CHAPTER_GENERATION
        ),
        model=model,
        target_type="chapter",
        target_id=chapter.pk,
        target_repr=(
            f"章節 #{chapter.pk} {chapter.display_no}〈{chapter.title}〉"
            + (segment_repr(1) if beat_segments else "")
        ),
        estimated_credits=estimate,
        streaming=True,
    )

    def generation_event(action, description, *, succeeded, details):
        """串流回傳後的真正結果；middleware 此時早已記完「已啟動」。"""
        log_event(
            request=request,
            actor=user,
            source=ActivityLog.Source.API,
            category=ActivityLog.Category.AI,
            action=action,
            description=description,
            succeeded=succeeded,
            target_type="chapter",
            target_id=chapter.pk,
            target_repr=f"章節 #{chapter.pk}",
            details={
                "book_id": book.pk,
                "model_id": model.pk,
                "estimated_credits": total_estimate,
                "chapter_estimated_credits": estimate,
                "character_ai_notes_estimated_credits": notes_estimate,
                **details,
            },
        )

    def event_stream():
        """章節生成的串流本體：邊收邊吐，最後結算。

        四種收場各有處置（見 recover）：完成、模型失敗、空回應、使用者主動斷線。
        共同原則是「原本已完成的章節絕不能被殘稿覆蓋」，以及「已經送到眼前的字
        照實計費」——那些字看得到、複製得走，站方的額度也已經花掉了。
        """
        pieces = []

        charged = {"amount": 0}   # recover 實際收了多少，斷線事件的稽核照這個數記
        # 每一輪模型呼叫（第 0 輪是正文本身，之後是未達字數的自動續寫）各有一筆 AI 記錄。
        # 進行中的永遠是最後一筆；先結束的那幾輪在 end 記下當時累計交付的字數。
        # 分段生成時每一段也是一輪，meta 記段號與拍號。
        rounds = [{"record": ai_record, "no": 0, "end": None, "meta": segment_meta(1) if beat_segments else {}}]

        def finish_records(total: int, finish) -> None:
            """結案本次所有 AI 記錄：實扣 total 依各輪交付順序分攤，加總恰為 total。

            進行中那一輪交給 ``finish(record, share)``；已先結案的輪次回填分攤到的點數。
            """
            shares, covered = [], 0
            delivered = count_chars("".join(pieces))
            for item in rounds:
                end = delivered if item["end"] is None else item["end"]
                capped = min(model.cost_for_chars(end), total) if end > 0 and total > 0 else 0
                shares.append(max(0, capped - covered))
                covered = max(covered, capped)
            for item, share in zip(rounds[:-1], shares):
                log = getattr(item["record"], "log", None)
                if log is None:
                    continue
                try:
                    AiCallLog.objects.filter(pk=log.pk).update(charged_credits=share)
                except Exception:
                    logger.exception("Unable to record continuation round charge")
            finish(rounds[-1]["record"], shares[-1])

        @transaction.atomic
        def recover(bill_partial: bool = False) -> str:
            """失敗處置：原本已完成→完整還原；原本是草稿→保留片段。
            bill_partial=True（使用者斷線或模型中途失敗）時，已經串流出去的字照實
            扣點；沒有有效片段或保存失敗時退還預扣。未使用的角色檢查額度一起退還。
            扣點一律以預估為上限，餘額不會因單次生成變負。"""
            partial = "".join(pieces)
            partial_cost = 0
            if bill_partial and partial.strip():
                partial_cost = min(estimate, model.cost_for_chars(count_chars(partial)))
            charged["amount"] = partial_cost

            def settle() -> bool:
                """結算預扣；回傳這次有沒有實際扣款。"""
                if partial_cost:
                    user.settle_credits(
                        total_estimate,
                        partial_cost,
                        site_text("tx.generate", no=chapter.display_no, title=chapter.title),
                        model.name,
                    )
                    return True
                user.settle_credits(total_estimate, 0, "")
                return False

            if original["status"] == Chapter.Status.DONE:
                chapter.content = original["content"]
                chapter.word_count = original["word_count"]
                chapter.status = Chapter.Status.DONE
                chapter.model_used = _surviving_model(original["model_used"])
                Chapter.objects.filter(
                    pk=chapter.pk, status=Chapter.Status.GENERATING, generation_token=claim_token,
                ).update(
                    content=chapter.content, word_count=chapter.word_count, status=chapter.status,
                    model_used=chapter.model_used, updated_at=timezone.now(),
                    generation_token="",
                )
                settle()
                return site_text("gen.restored_paid" if partial_cost else "gen.restored")
            chapter.content = partial.strip() or original["content"]
            chapter.word_count = count_chars(chapter.content)
            chapter.status = Chapter.Status.DRAFT
            # 有留下片段就是本次模型寫的；一個字都沒收到則歸還原本的出處
            chapter.model_used = _surviving_model(model if pieces else original["model_used"])
            try:
                write_generated_chapter(
                    chapter,
                    {"content": chapter.content, "word_count": chapter.word_count,
                     "status": chapter.status, "model_used_id": chapter.model_used_id},
                    ChapterRevision.Source.AI_PARTIAL, claim_token,
                )
            except (RevisionStorageError, RevisionConflict):
                logger.exception("Unable to preserve chapter revision; original content retained")
                partial_cost = 0
                charged["amount"] = 0
                chapter.content = original["content"]
                chapter.word_count = original["word_count"]
                chapter.status = original["status"]
                chapter.model_used = _surviving_model(original["model_used"])
                Chapter.objects.filter(
                    pk=chapter.pk, status=Chapter.Status.GENERATING, generation_token=claim_token,
                ).update(
                    **{**original, "model_used": chapter.model_used},
                    generation_token="", updated_at=timezone.now(),
                )
                settle()
                return site_text("revision.failed")
            if settle():
                return site_text("gen.partial_paid")
            return site_text("gen.partial_kept") if pieces else site_text("gen.no_charge")

        def stop_on_loop(period):
            """模型卡在重複迴圈：只留迴圈前的內容，比照模型中途失敗處置，重複的部分不保留也不計費。"""
            received = "".join(pieces)
            kept = kept_before_loop(received, period)
            looped_chars = count_chars(received) - count_chars(kept)
            pieces[:] = [kept] if kept else []
            note = recover(bill_partial=True)
            finish_records(charged["amount"], lambda record, share: record.finish(
                status=AiCallLog.Status.FAILED,
                charged_credits=share,
                error_type="RepetitionLoop",
                error_message="模型重複輸出同一段文字，已自動停止並刪除重複的部分。",
                meta={
                    **rounds[-1]["meta"],
                    "loop_period": period, "kept_chars": count_chars(kept), "looped_chars": looped_chars,
                },
            ))
            generation_event(
                "ai.chapter_generation_failed",
                "章節生成重複輸出，已自動停止",
                succeeded=False,
                details={
                    "reason": "repetition_loop",
                    "loop_period": period,
                    "partial_chars": count_chars(kept),
                    "looped_chars": looped_chars,
                    "charged_credits": charged["amount"],
                    "result_status": chapter.status,
                    "restored_previous_content": original["status"] == Chapter.Status.DONE,
                },
            )
            event = {
                "error": f"{site_text('gen.repetition_stopped')} {note}", "status": chapter.status,
                "cost": charged["amount"], "chapter_cost": charged["amount"],
                "character_ai_notes_cost": 0, "balance": user.credits,
            }
            if chapter.status != Chapter.Status.DONE:
                # 畫面上還留著已串流的重複文字；帶回伺服器保存的草稿，前端照它重繪。
                event["content"] = chapter.content
            return event

        guard = RepetitionGuard()   # 跨輪共用：續寫接在同一份正文後面，迴圈偵測也看整份
        loop_period = None

        def stream_round(round_messages, record, *, continuation, sentinel=True):
            """串流一次模型呼叫，逐段推給前端；回傳（迴圈週期, 收場）。

            收場是 ``end``（上游正常結束）、``loop``（偵測到重複迴圈）或 ``sentinel``
            （續寫回應以「本章已完」開頭，整輪丟棄）。續寫時先緩衝開頭幾個字，確定不是
            哨兵、也算好與前文的接縫後才開始推送。分段生成的後續段沒有哨兵（sentinel=False），
            只緩衝到第一個非空白字元、算好接縫；整段只回空白時什麼都不推。
            """
            upstream = services.stream_chat(model.openrouter_id, round_messages, config, record=record)
            buffer, deciding = "", continuation
            try:
                for delta in upstream:
                    if deciding:
                        buffer += delta
                        if sentinel:
                            state = _sentinel_state(buffer)
                        else:
                            state = "text" if buffer.strip() else "pending"
                        if state == "done":
                            return None, "sentinel"
                        if state == "pending":
                            continue
                        deciding = False
                        delta = _continuation_seam("".join(pieces), buffer)
                    pieces.append(delta)
                    yield sse({"delta": delta})
                    period = guard.feed(delta)
                    if period:
                        # 卡在重複迴圈：不等上游寫到 token 上限，下面的 finally 會關閉連線。
                        return period, "loop"
                if deciding and buffer.strip():
                    # 整輪只回了哨兵的前半（例如「（本章」）：同樣視為本章已完。
                    return None, "sentinel"
                return None, "end"
            finally:
                # for 不會將 close 傳給上游；明確結束 iterator 才會釋放 HTTP 連線。
                # 清理錯誤不可取代 GeneratorExit，否則會跳過已交付片段的結算。
                try:
                    close = getattr(upstream, "close", None)
                    if callable(close):
                        close()
                except Exception:
                    logger.exception("Unable to close upstream chapter stream")

        def continue_chapter():
            """未達字數的自動續寫；回傳迴圈週期（沒有迴圈時為 None）。

            只在正文串流正常結束後進來。每一輪把目前全文當成 assistant 訊息、再接一則
            續寫指令，新的字直接接在同一個 SSE 串流後面；達標、哨兵或新增太少就停。
            """
            for round_no in range(1, CONTINUATION_MAX_ROUNDS + 1):
                written_text = "".join(pieces)
                written = count_chars(written_text)
                if not written_text.strip() or written >= target_chars * CONTINUATION_THRESHOLD:
                    return None
                # 上一輪的呼叫到此結束：先結案它的記錄，實扣點數等整章結算後再回填。
                previous = rounds[-1]
                previous["end"] = written
                previous_start = previous["meta"].get("written_before", 0)
                previous["record"].finish(meta={
                    "mode": mode, **previous["meta"], "round_chars": written - previous_start,
                })
                record = start_call(
                    request=request,
                    actor=user,
                    purpose=AiCallLog.Purpose.CHAPTER_GENERATION,
                    model=model,
                    target_type="chapter",
                    target_id=chapter.pk,
                    target_repr=(
                        f"章節 #{chapter.pk} {chapter.display_no}〈{chapter.title}〉"
                        f"（自動續寫第 {round_no} 輪）"
                    ),
                    streaming=True,
                )
                rounds.append({
                    "record": record, "no": round_no, "end": None,
                    "meta": {"continuation_round": round_no, "written_before": written},
                })
                round_messages = [
                    *messages,
                    {"role": "assistant", "content": written_text.strip()},
                    {"role": "user", "content": CONTINUATION_PROMPT.format(
                        written=written, target=target_chars, sentinel=CONTINUATION_DONE_SENTINEL,
                    )},
                ]
                period, outcome = yield from stream_round(round_messages, record, continuation=True)
                if period:
                    return period
                added = count_chars("".join(pieces)) - written
                rounds[-1]["meta"]["round_chars"] = added
                if outcome == "sentinel":
                    rounds[-1]["meta"]["discarded_sentinel"] = True
                    return None
                if added < CONTINUATION_MIN_ADDED_CHARS:
                    return None
            return None

        def write_segments():
            """依對話節拍分段生成；回傳（第 1 段的迴圈週期, 後續段的狀況）。

            第 1 段把指令接在原 user 訊息最後，失敗或卡在迴圈時照主回合處置（例外往外拋、
            迴圈週期交給 stop_on_loop）。第 2 段起帶著目前全文當 assistant 訊息、再接一則指令，
            新的字接在同一個串流後面；寫得少也照樣進下一段，回空白就跳過。後續段失敗或卡在
            迴圈只停掉後面的段，先前的正文照常保存（迴圈切掉重複的部分），狀況比照自動續寫。
            """
            total = len(beat_segments)
            first = beat_segments[0]
            instruction = segment_instruction(beat_label, first, first=True, last=total == 1)
            first_messages = [*messages[:-1], {
                "role": messages[-1]["role"], "content": f"{messages[-1]['content']}\n\n{instruction}",
            }]
            period, _ = yield from stream_round(first_messages, ai_record, continuation=False)
            if period:
                return period, None
            for index in range(2, total + 1):
                written_text = "".join(pieces)
                written = count_chars(written_text)
                if not written_text.strip():
                    # 第 1 段回空：照主回合空回應處置，不再往下寫。
                    return None, None
                previous = rounds[-1]
                previous["end"] = written
                previous_start = previous["meta"].get("written_before", 0)
                previous["record"].finish(meta={
                    "mode": mode, **previous["meta"], "round_chars": written - previous_start,
                })
                record = start_call(
                    request=request,
                    actor=user,
                    purpose=AiCallLog.Purpose.CHAPTER_GENERATION,
                    model=model,
                    target_type="chapter",
                    target_id=chapter.pk,
                    target_repr=f"章節 #{chapter.pk} {chapter.display_no}〈{chapter.title}〉{segment_repr(index)}",
                    streaming=True,
                )
                rounds.append({
                    "record": record, "no": index - 1, "end": None,
                    "meta": {**segment_meta(index), "written_before": written},
                })
                segment = beat_segments[index - 1]
                round_messages = [
                    *messages,
                    {"role": "assistant", "content": written_text.strip()},
                    {"role": "user", "content": segment_instruction(
                        beat_label, segment, first=False, last=index == total,
                    )},
                ]
                try:
                    period, _ = yield from stream_round(round_messages, record, continuation=True, sentinel=False)
                except services.LlmError as exc:
                    return None, {"error": exc}
                rounds[-1]["meta"]["round_chars"] = count_chars("".join(pieces)) - written
                if not rounds[-1]["meta"]["round_chars"] and not period:
                    rounds[-1]["meta"]["empty_segment"] = True
                if period:
                    received = "".join(pieces)
                    kept = kept_before_loop(received, period)
                    pieces[:] = [kept] if kept else []
                    return None, {
                        "loop_period": period, "looped_chars": count_chars(received) - count_chars(kept),
                    }
            return None, None

        # 續寫只是加分：續寫那一輪失敗或卡在迴圈時，主回合與先前各輪的正文照常保存。
        # 分段生成的後續段同理（狀況也記在 continuation_issue），分段時不再跑自動續寫。
        continuation_issue = None
        try:
            if beat_segments:
                loop_period, continuation_issue = yield from write_segments()
            else:
                loop_period, _ = yield from stream_round(messages, ai_record, continuation=False)
            if mode == "rewrite" and not loop_period and not beat_segments:
                try:
                    continuation_loop = yield from continue_chapter()
                except services.LlmError as exc:
                    continuation_issue = {"error": exc}
                else:
                    if continuation_loop:
                        received = "".join(pieces)
                        kept = kept_before_loop(received, continuation_loop)
                        pieces[:] = [kept] if kept else []
                        continuation_issue = {
                            "loop_period": continuation_loop,
                            "looped_chars": count_chars(received) - count_chars(kept),
                        }
        except services.LlmError as exc:
            note = recover(bill_partial=True)
            finish_records(charged["amount"], lambda record, share, exc=exc: record.failed(exc, charged_credits=share))
            generation_event(
                "ai.chapter_generation_failed",
                "章節生成失敗",
                succeeded=False,
                details={
                    "reason": "llm_error",
                    "error_type": type(exc).__name__,
                    "partial_chars": count_chars("".join(pieces)),
                    "charged_credits": charged["amount"],
                    "result_status": chapter.status,
                    "restored_previous_content": original["status"] == Chapter.Status.DONE,
                },
            )
            yield sse({
                "error": f"{services.llm_error_message(exc)} {note}", "status": chapter.status,
                "cost": charged["amount"], "chapter_cost": charged["amount"],
                "character_ai_notes_cost": 0, "balance": user.credits,
            })
            return
        except GeneratorExit:
            # 使用者中途斷線：內容已花費 OpenRouter 額度，依實際收到的字數計費
            recover(bill_partial=True)
            partial_chars = count_chars("".join(pieces))
            finish_records(charged["amount"], lambda record, share: record.disconnected(
                charged_credits=share,
                error_type="ClientDisconnected",
                error_message="使用者中途關閉連線，已保留收到的片段。",
            ))
            generation_event(
                "ai.chapter_generation_disconnected",
                "章節生成中途斷線",
                succeeded=False,
                details={
                    "reason": "client_disconnected",
                    "partial_chars": partial_chars,
                    "charged_credits": charged["amount"],
                    "result_status": chapter.status,
                },
            )
            raise
        except Exception as exc:
            note = recover(bill_partial=True)
            finish_records(charged["amount"], lambda record, share, exc=exc: record.failed(exc, charged_credits=share))
            generation_event(
                "ai.chapter_generation_failed",
                "章節生成發生未預期錯誤",
                succeeded=False,
                details={
                    "reason": "unexpected_error",
                    "error_type": type(exc).__name__,
                    "partial_chars": count_chars("".join(pieces)),
                    "charged_credits": charged["amount"],
                    "result_status": chapter.status,
                    "restored_previous_content": original["status"] == Chapter.Status.DONE,
                },
            )
            yield sse({
                "error": f"{site_text('gen.error_unexpected')}{note}", "status": chapter.status,
                "cost": charged["amount"], "chapter_cost": charged["amount"],
                "character_ai_notes_cost": 0, "balance": user.credits,
            })
            return

        if loop_period:
            yield sse(stop_on_loop(loop_period))
            return

        content = "".join(pieces).strip()
        if not content:
            note = recover()
            finish_records(0, lambda record, share: record.finish(
                status=AiCallLog.Status.FAILED,
                charged_credits=0,
                error_type="EmptyResponse",
                error_message="模型沒有回傳任何內容。",
            ))
            generation_event(
                "ai.chapter_generation_failed",
                "章節生成收到空回應",
                succeeded=False,
                details={
                    "reason": "empty_response",
                    "partial_chars": 0,
                    "result_status": chapter.status,
                    "restored_previous_content": original["status"] == Chapter.Status.DONE,
                },
            )
            yield sse({"error": f"{site_text('gen.error_empty')}{note}", "status": chapter.status})
            return
        chars = count_chars(content)
        # 展示給作者的「預估扣除」就是這一次的上限：提示要求「至少 N 字」，
        # 模型寫超過時超出的部分不加收，餘額也就不可能因單次生成變負。
        cost = min(model.cost_for_chars(chars), estimate)
        try:
            # 正文、版本與會員帳本一起提交；帳本失敗不能留下免費成稿。
            # 角色註記的預扣仍保留給下面獨立的後處理交易。
            with transaction.atomic():
                write_generated_chapter(
                    chapter, {"content": content, "word_count": chars, "status": Chapter.Status.DONE},
                    ChapterRevision.Source.AI, claim_token,
                )
                user.settle_credits(
                    estimate,
                    cost,
                    site_text("tx.generate", no=chapter.display_no, title=chapter.title),
                    model.name,
                )
        except (RevisionStorageError, RevisionConflict, DatabaseError) as exc:
            note = recover()
            finish_records(0, lambda record, share, exc=exc: record.failed(exc))
            generation_event(
                "ai.chapter_generation_failed", "章節版本保存失敗", succeeded=False,
                details={"reason": "revision_failed", "result_status": chapter.status},
            )
            yield sse({"error": f"{site_text('revision.failed')} {note}", "status": chapter.status})
            return
        def finish_last(record, share):
            meta = {**rounds[-1]["meta"], "result_chars": chars, "mode": mode}
            if continuation_issue is None:
                record.finish(charged_credits=share, meta=meta)
            elif "error" in continuation_issue:
                record.failed(continuation_issue["error"], charged_credits=share)
            else:
                record.finish(
                    status=AiCallLog.Status.FAILED,
                    charged_credits=share,
                    error_type="RepetitionLoop",
                    error_message=(
                        "分段生成時模型重複輸出同一段文字，已停止後面的分段並刪除重複的部分；先前的正文照常保存。"
                        if beat_segments else
                        "續寫時模型重複輸出同一段文字，已停止續寫並刪除重複的部分；先前的正文照常保存。"
                    ),
                    meta={**meta, "loop_period": continuation_issue["loop_period"],
                          "looped_chars": continuation_issue["looped_chars"]},
                )

        finish_records(cost, finish_last)
        issue_label = (
            None if continuation_issue is None
            else "llm_error" if "error" in continuation_issue else "repetition_loop"
        )
        generation_event(
            "ai.chapter_generation_completed",
            "章節生成完成",
            succeeded=True,
            details={
                "output_chars": chars,
                "continuation_rounds": 0 if beat_segments else len(rounds) - 1,
                "continuation_issue": None if beat_segments else issue_label,
                # 分段生成：規劃幾段、實際跑了幾段、後續段出了什麼狀況（沒分段時段數為 0）。
                "beat_segments": len(beat_segments),
                "beat_segments_run": len(rounds) if beat_segments else 0,
                "beat_segment_issue": issue_label if beat_segments else None,
                "charged_credits": cost,
                "balance_after": user.credits,
                "result_status": chapter.status,
            },
        )
        ai_note_updates, ai_notes_warning, notes_cost = [], "", 0
        if characters:
            # 先告訴畫面正執行生成後的必要檢查。瀏覽器若恰在此刻中斷，
            # 伺服器仍會完成註記更新，避免完整正文已交付卻漏掉角色連續性。
            try:
                yield sse(
                    {
                        "ai_notes_updating": True,
                        "message": site_text("studio.character_ai_notes_updating"),
                    }
                )
            except GeneratorExit:
                try:
                    _update_character_ai_notes(
                        request, user, book, chapter, model, config, characters,
                        reserved_credits=notes_estimate,
                    )
                finally:
                    # 此處關閉後不會再執行摘要，須退回它尚未使用的預扣。
                    if recap_estimate:
                        user.settle_credits(recap_estimate, 0, "")
                raise
            ai_note_updates, ai_notes_warning, notes_cost = _update_character_ai_notes(
                request, user, book, chapter, model, config, characters,
                reserved_credits=notes_estimate,
            )
        recap_cost, recap_warning = 0, ""
        if recap_estimate:
            # 與角色註記相同：先告知畫面；瀏覽器此刻中斷，伺服器仍完成摘要（或退回預扣）。
            try:
                yield sse({"recap_updating": True, "message": site_text("studio.recap_updating")})
            except GeneratorExit:
                _auto_recap(request, user, book, chapter, model, config, recap_estimate)
                raise
            recap_cost, recap_warning = _auto_recap(request, user, book, chapter, model, config, recap_estimate)
        done_event = {
                "done": True,
                "cost": cost + notes_cost + recap_cost,
                "chapter_cost": cost,
                "character_ai_notes_cost": notes_cost,
                "recap_cost": recap_cost,
                "recap_warning": recap_warning,
                "balance": user.credits,
                "words": chars,
                "model": model.name,
                "character_ai_note_updates": ai_note_updates,
                "ai_notes_warning": ai_notes_warning,
        }
        if continuation_issue is not None:
            # 續寫出狀況時畫面上可能留著已刪除的重複文字；帶回實際保存的正文，前端照它重繪。
            done_event["content"] = content
        yield sse(done_event)

    def abandon_generation():
        """回應未開始消耗就關閉：沒有交付內容，完整退還且恢復原生成狀態。"""
        with transaction.atomic():
            user.settle_credits(total_estimate, 0, "")
            release_claim()
        ai_record.disconnected(
            charged_credits=0,
            error_type="ClientDisconnected",
            error_message="使用者在生成串流開始前關閉連線。",
        )
        generation_event(
            "ai.chapter_generation_disconnected",
            "章節生成中途斷線",
            succeeded=False,
            details={
                "reason": "client_disconnected",
                "partial_chars": 0,
                "charged_credits": 0,
                "result_status": original["status"],
            },
        )

    return event_stream_response(_GenerationStream(event_stream(), abandon_generation, release_slot))
