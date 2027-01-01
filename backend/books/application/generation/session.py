"""一次章節生成的生命週期：搶佔與預扣、串流、結算，以及失敗時把章節和額度放回去。"""
import logging
from collections.abc import Callable, Generator

from django.db import DatabaseError, transaction

from accounts.reservations import ReservationClosed, refund, reserve_group, settle
from audit.ai_log import start_call
from audit.models import ActivityLog, AiCallLog
from audit.services import log_event
from core.db_errors import drop_lost_connection
from core.streaming import sse_event as sse
from core.texts import site_text

from ... import services
from ...models import Chapter
from ...recaps import RecapError, generate_recap
from ...revision_models import ChapterRevision
from ...revisions import RevisionConflict, RevisionStorageError
from ...utils import count_chars
from ..character_notes import NotesOutcome, update_character_ai_notes
from .claim import ChapterClaim, surviving_model
from .plan import GenerationPlan, GenerationRejected, WritingBrief
from .writing import CallRounds, Draft, FollowUpIssue, RoundStreamer, WritingOutcome, writer_for

logger = logging.getLogger(__name__)


def _open_record(request, plan: GenerationPlan, purpose: str, label: str = "", **options):
    """開一筆本章的 AI 呼叫記錄；label 是章名後面的分段或續寫輪次。"""
    chapter = plan.chapter
    return start_call(
        request=request, actor=request.user, purpose=purpose, model=plan.model,
        target_type="chapter", target_id=chapter.pk,
        target_repr=f"章節 #{chapter.pk} {chapter.display_no}〈{chapter.title}〉{label}",
        streaming=True, **options,
    )


def _give_back(user, holds, claim: ChapterClaim) -> None:
    """什麼都還沒交付就收手：整筆預扣退回，章節放回搶佔前的狀態。"""
    with transaction.atomic():
        for hold in holds.values():
            refund(user, hold)
        claim.release()


def start_generation(request, plan: GenerationPlan, brief: WritingBrief) -> "ChapterGeneration":
    """搶佔生成權並預扣；任何一步不成都不留下搶佔、版本或扣款，改擲 GenerationRejected。"""
    user, estimates = request.user, plan.estimates
    try:
        with transaction.atomic():
            claim = ChapterClaim.acquire(plan.chapter)
            if claim is None:
                raise GenerationRejected("chapter_busy", site_text("errors.busy"), 409)
            holds = reserve_group(
                user, {"chapter": estimates.chapter, "notes": estimates.notes, "recap": estimates.recap},
                operation_id=claim.token, target_id=plan.chapter.pk,
            )
            if holds is None:
                raise GenerationRejected(
                    "insufficient_credits", site_text("dialog.insufficient_title"), 402, balance=user.credits,
                )
    except RevisionStorageError as exc:
        raise GenerationRejected("revision_failed", site_text("revision.failed"), 503) from exc

    beats = brief.beats
    try:
        record = _open_record(
            request, plan, plan.mode.purpose, beats.record_label(1) if beats else "",
            estimated_credits=plan.estimates.chapter,
        )
        rounds = CallRounds(record, beats.record_meta(1) if beats else {})
        return ChapterGeneration(request, plan, brief, claim, rounds, holds)
    except Exception:
        # 預扣已經成立、串流還沒交出去：沒有人會替這次生成收場，在這裡退回並保留原本的錯誤。
        _give_back(user, holds, claim)
        raise


class ChapterGeneration:
    """持有生成權與預扣的一次生成；events() 是推給前端的串流。

    收場有四種：完成、模型失敗、空回應、使用者主動斷線。共同原則是「原本已完成的章節
    絕不能被殘稿覆蓋」，以及「已經送到眼前的字照實計費」——那些字看得到、複製得走，
    站方的額度也已經花掉了。
    """

    def __init__(
        self, request, plan: GenerationPlan, brief: WritingBrief, claim: ChapterClaim, rounds: CallRounds, holds,
    ):
        self.request = request
        self.user = request.user
        self.plan = plan
        self.brief = brief
        self.claim = claim
        self.rounds = rounds
        self.holds = holds
        self.chapter = plan.chapter
        self.draft = Draft()
        # 失敗處置實際收了多少；失敗與斷線的稽核照這個數記。
        self.charged = 0

    def events(self) -> Generator[str, None, None]:
        """邊收邊吐，最後結算；讀到一半被關閉時依已交付的字數結算。"""
        stream = RoundStreamer(
            self.plan, self.brief, self.draft, self.rounds,
            open_record=lambda label: _open_record(
                self.request, self.plan, AiCallLog.Purpose.CHAPTER_GENERATION, label,
            ),
            keep_alive=self.claim.keep_alive,
        )
        try:
            outcome = yield from writer_for(self.plan, self.brief).write(stream)
        except RevisionConflict as exc:
            yield sse(self._save_failed(exc))
            return
        except services.LlmError as exc:
            note = self._stop_on_error("章節生成失敗", exc, reason="llm_error")
            yield sse(self._stopped_event(f"{services.llm_error_message(exc)} {note}"))
            return
        except GeneratorExit:
            self._client_left()
            raise
        except Exception as exc:
            note = self._stop_on_error("章節生成發生未預期錯誤", exc, reason="unexpected_error")
            yield sse(self._stopped_event(f"{site_text('gen.error_unexpected')}{note}"))
            return

        if outcome.loop_period:
            yield sse(self._stop_on_loop(outcome.loop_period))
            return
        content = self.draft.text.strip()
        if not content:
            yield sse(self._empty_response())
            return
        chars = count_chars(content)
        # 展示給作者的「預估扣除」就是這一次的上限：提示要求「至少 N 字」，
        # 模型寫超過時超出的部分不加收，餘額也就不可能因單次生成變負。
        cost = min(self.plan.model.cost_for_chars(chars), self.plan.estimates.chapter)
        try:
            self._commit(content, chars, cost)
        except (RevisionStorageError, RevisionConflict, ReservationClosed, DatabaseError) as exc:
            yield sse(self._save_failed(exc))
            return
        self._record_completion(outcome, chars, cost)
        yield from self._finish(outcome, content, chars, cost)

    def abandon(self) -> None:
        """回應未開始消耗就關閉：沒有交付內容，完整退還且恢復原生成狀態。"""
        _give_back(self.user, self.holds, self.claim)
        self.rounds.current.record.disconnected(
            charged_credits=0,
            error_type="ClientDisconnected",
            error_message="使用者在生成串流開始前關閉連線。",
        )
        self._log(
            "ai.chapter_generation_disconnected", "章節生成中途斷線", succeeded=False,
            reason="client_disconnected", partial_chars=0, charged_credits=0,
            result_status=self.claim.original.status,
        )

    def _commit(self, content: str, chars: int, cost: int) -> None:
        """正文、版本與會員帳本一起提交；帳本失敗不能留下免費成稿。

        角色註記與前情摘要的預扣仍保留給之後各自獨立的後處理交易。
        """
        chapter = self.chapter
        with transaction.atomic():
            self.claim.write(
                {"content": content, "word_count": chars, "status": Chapter.Status.DONE,
                 "model_used": surviving_model(self.plan.model)},
                ChapterRevision.Source.AI,
            )
            settle(
                self.user, self.holds["chapter"], cost,
                site_text("tx.generate", no=chapter.display_no, title=chapter.title),
                self.plan.model.name,
            )

    def _record_completion(self, outcome: WritingOutcome, chars: int, cost: int) -> None:
        beats, issue = self.brief.beats, outcome.issue
        self._close_records(cost, lambda record, share: self._finish_last_record(record, share, issue, chars))
        issue_label = issue.label if issue is not None else None
        self._log(
            "ai.chapter_generation_completed", "章節生成完成", succeeded=True,
            output_chars=chars,
            continuation_rounds=0 if beats else len(self.rounds) - 1,
            continuation_issue=None if beats else issue_label,
            # 分段生成：規劃幾段、實際跑了幾段、後續段出了什麼狀況（沒分段時段數為 0）。
            beat_segments=len(beats),
            beat_segments_run=len(self.rounds) if beats else 0,
            beat_segment_issue=issue_label if beats else None,
            charged_credits=cost,
            balance_after=self.user.credits,
            result_status=self.chapter.status,
        )

    def _finish_last_record(self, record, share: int, issue: FollowUpIssue | None, chars: int) -> None:
        """最後一輪的記錄：續寫或後續分段出狀況時記成失敗，但已保存的正文照常收費。"""
        meta = {**self.rounds.current.meta, "result_chars": chars, "mode": self.plan.mode.name}
        if issue is None:
            record.finish(charged_credits=share, meta=meta)
        elif issue.error is not None:
            record.failed(issue.error, charged_credits=share)
        else:
            record.finish(
                status=AiCallLog.Status.FAILED,
                charged_credits=share,
                error_type="RepetitionLoop",
                error_message=(
                    "分段生成時模型重複輸出同一段文字，已停止後面的分段並刪除重複的部分；先前的正文照常保存。"
                    if self.brief.beats else
                    "續寫時模型重複輸出同一段文字，已停止續寫並刪除重複的部分；先前的正文照常保存。"
                ),
                meta={**meta, "loop_period": issue.loop_period, "looped_chars": issue.looped_chars},
            )

    def _finish(
        self, outcome: WritingOutcome, content: str, chars: int, cost: int,
    ) -> Generator[str, None, None]:
        """正文已交付並結算：做完生成後的檢查，再推完成事件。"""
        estimates = self.plan.estimates
        notes = NotesOutcome([], "", 0)
        if self.plan.characters:
            notes = yield from self._announce_then(
                {"ai_notes_updating": True, "message": site_text("studio.character_ai_notes_updating")},
                self._update_character_notes,
                # 此處關閉後不會再執行摘要，須退回它尚未使用的預扣。
                if_gone=self._refund_recap,
            )
        recap_cost, recap_warning = 0, ""
        if estimates.recap:
            recap_cost, recap_warning = yield from self._announce_then(
                {"recap_updating": True, "message": site_text("studio.recap_updating")},
                self._update_recap,
            )
        if notes.warning or recap_warning:
            self.user.refresh_from_db(fields=["credits"])
        done = {
            "done": True,
            "cost": cost + notes.cost + recap_cost,
            "chapter_cost": cost,
            "character_ai_notes_cost": notes.cost,
            "recap_cost": recap_cost,
            "recap_warning": recap_warning,
            "balance": self.user.credits,
            "words": chars,
            "model": self.plan.model.name,
            "character_ai_note_updates": notes.updates,
            "ai_notes_warning": notes.warning,
        }
        if outcome.issue is not None:
            # 續寫出狀況時畫面上可能留著已刪除的重複文字；帶回實際保存的正文，前端照它重繪。
            done["content"] = content
        yield sse(done)

    @staticmethod
    def _announce_then(announcement: dict, step: Callable, *, if_gone: Callable | None = None):
        """先告訴畫面正在做哪一項生成後的檢查，再執行它並回傳結果。

        瀏覽器若恰在此刻中斷，伺服器仍把這一項做完，避免完整正文已交付卻漏掉角色連續性
        或摘要；if_gone 處理排在後面、不會再執行的項目。
        """
        try:
            yield sse(announcement)
        except GeneratorExit:
            try:
                step()
            finally:
                if if_gone is not None:
                    if_gone()
            raise
        return step()

    def _update_character_notes(self) -> NotesOutcome:
        plan = self.plan
        return update_character_ai_notes(
            self.request, self.user, plan.book, self.chapter, plan.model, plan.config, plan.characters,
            hold=self.holds["notes"],
        )

    def _update_recap(self) -> tuple[int, str]:
        """正文已結算後的前情摘要：失敗只退回摘要預扣並回警示，正文與正文費用不受影響。"""
        plan = self.plan
        fresh = Chapter.objects.filter(
            pk=self.chapter.pk, book_id=plan.book.pk, book__owner_id=self.user.pk,
            status=Chapter.Status.DONE, content=self.chapter.content,
        ).first()
        if fresh is None:
            self._refund_recap()
            return 0, site_text("studio.recap_warning")
        try:
            recap = generate_recap(
                request=self.request, user=self.user, book=plan.book, chapter=fresh, model=plan.model,
                config=plan.config, hold=self.holds["recap"],
            )
        except RecapError:
            # generate_recap 已退回預扣並記錄失敗。
            return 0, site_text("studio.recap_warning")
        return recap.charged_credits, ""

    def _refund_recap(self) -> None:
        if self.plan.estimates.recap:
            refund(self.user, self.holds["recap"])

    def _client_left(self) -> None:
        """使用者中途斷線：內容已花費 OpenRouter 額度，依實際收到的字數計費。"""
        self._recover(bill_partial=True)
        partial_chars = self.draft.chars
        self._close_records(self.charged, lambda record, share: record.disconnected(
            charged_credits=share,
            error_type="ClientDisconnected",
            error_message="使用者中途關閉連線，已保留收到的片段。",
        ))
        self._log(
            "ai.chapter_generation_disconnected", "章節生成中途斷線", succeeded=False,
            reason="client_disconnected", partial_chars=partial_chars, charged_credits=self.charged,
            result_status=self.chapter.status,
        )

    def _stop_early(self, description: str, finish: Callable, **details) -> str:
        """模型中途失敗的共同收場：處置已收到的片段並結算、結案記錄、寫稽核；回傳給作者的處置說明。"""
        note = self._recover(bill_partial=True)
        self._close_records(self.charged, finish)
        self._log(
            "ai.chapter_generation_failed", description, succeeded=False,
            **details,
            partial_chars=self.draft.chars,
            charged_credits=self.charged,
            result_status=self.chapter.status,
            restored_previous_content=self.claim.original.was_done,
        )
        return note

    def _stop_on_error(self, description: str, error: Exception, *, reason: str) -> str:
        """模型呼叫擲出例外：進行中的那筆記錄記成失敗，其餘照共同收場。"""
        def failed(record, share):
            record.failed(error, charged_credits=share)

        return self._stop_early(description, failed, reason=reason, error_type=type(error).__name__)

    def _stopped_event(self, message: str) -> dict:
        """已收到的片段照實計費時，推給前端的錯誤事件。"""
        return {
            "error": message, "status": self.chapter.status,
            "cost": self.charged, "chapter_cost": self.charged,
            "character_ai_notes_cost": 0, "balance": self.user.credits,
        }

    def _stop_on_loop(self, period: int) -> dict:
        """模型卡在重複迴圈：只留迴圈前的內容，比照模型中途失敗處置，重複的部分不保留也不計費。"""
        looped_chars = self.draft.cut_loop(period)
        note = self._stop_early(
            "章節生成重複輸出，已自動停止",
            lambda record, share: record.finish(
                status=AiCallLog.Status.FAILED,
                charged_credits=share,
                error_type="RepetitionLoop",
                error_message="模型重複輸出同一段文字，已自動停止並刪除重複的部分。",
                meta={
                    **self.rounds.current.meta, "loop_period": period,
                    "kept_chars": self.draft.chars, "looped_chars": looped_chars,
                },
            ),
            reason="repetition_loop", loop_period=period, looped_chars=looped_chars,
        )
        event = self._stopped_event(f"{site_text('gen.repetition_stopped')} {note}")
        if self.chapter.status != Chapter.Status.DONE:
            # 畫面上還留著已串流的重複文字；帶回伺服器保存的草稿，前端照它重繪。
            event["content"] = self.chapter.content
        return event

    def _empty_response(self) -> dict:
        note = self._recover()
        self._close_records(0, lambda record, share: record.finish(
            status=AiCallLog.Status.FAILED,
            charged_credits=0,
            error_type="EmptyResponse",
            error_message="模型沒有回傳任何內容。",
        ))
        self._log(
            "ai.chapter_generation_failed", "章節生成收到空回應", succeeded=False,
            reason="empty_response", partial_chars=0, result_status=self.chapter.status,
            restored_previous_content=self.claim.original.was_done,
        )
        return {"error": f"{site_text('gen.error_empty')}{note}", "status": self.chapter.status}

    def _save_failed(self, exc: Exception) -> dict:
        note = self._recover()
        self._close_records(0, lambda record, share: record.failed(exc))
        self._log(
            "ai.chapter_generation_failed", "章節版本保存失敗", succeeded=False,
            reason="revision_failed", result_status=self.chapter.status,
        )
        if note == site_text("gen.reservation_closed"):
            return {"error": note, "status": self.chapter.status, "balance": self.user.credits, "cost": 0}
        reason = site_text("revision.failed")   # 連片段也存不進版本時，_recover() 回的就是同一句
        return {"error": reason if note == reason else f"{reason} {note}", "status": self.chapter.status}

    def _recover(self, *, bill_partial: bool = False) -> str:
        try:
            return self._save_or_restore(bill_partial)
        except (ReservationClosed, DatabaseError) as error:
            # 結算已回滾，不留下本次的殘稿或扣款。回收過的步驟不會再退款。
            if isinstance(error, DatabaseError):
                drop_lost_connection()
                logger.exception("Unable to settle partial chapter %s", self.chapter.pk)
            self.charged = 0
            _give_back(self.user, self.holds, self.claim)
            self.user.refresh_from_db(fields=["credits"])
            try:
                self.chapter.refresh_from_db()
            except Chapter.DoesNotExist:
                self.chapter.status = self.claim.original.status
            return site_text("gen.reservation_closed") if isinstance(error, ReservationClosed) else site_text("revision.failed")

    @transaction.atomic
    def _save_or_restore(self, bill_partial: bool) -> str:
        """失敗處置：原本已完成→完整還原；原本是草稿→保留片段。回傳給作者的處置說明。

        bill_partial=True（使用者斷線或模型中途失敗）時，已經串流出去的字照實扣點；
        沒有有效片段或保存失敗時退還預扣。未使用的角色檢查與摘要額度一起退還。
        扣點一律以預估為上限，餘額不會因單次生成變負。
        """
        partial = self.draft.text
        self.charged = self._partial_cost(partial) if bill_partial else 0
        if self.claim.original.was_done:
            self.claim.restore()
            self._settle_failure()
            return site_text("gen.restored_paid" if self.charged else "gen.restored")
        try:
            self._keep_partial(partial)
        except (RevisionStorageError, RevisionConflict):
            logger.exception("Unable to preserve chapter revision; original content retained")
            self.charged = 0
            self.claim.restore()
            self._settle_failure()
            return site_text("revision.failed")
        if self._settle_failure():
            return site_text("gen.partial_paid")
        return site_text("gen.partial_kept") if self.draft.received else site_text("gen.no_charge")

    def _partial_cost(self, partial: str) -> int:
        if not partial.strip():
            return 0
        return min(self.plan.estimates.chapter, self.plan.model.cost_for_chars(count_chars(partial)))

    def _keep_partial(self, partial: str) -> None:
        """把收到的片段存成草稿；一個字都沒收到時維持原本的內容。"""
        chapter, original = self.chapter, self.claim.original
        chapter.content = partial.strip() or original.content
        chapter.word_count = count_chars(chapter.content)
        chapter.status = Chapter.Status.DRAFT
        # 有留下片段就是本次模型寫的；一個字都沒收到則歸還原本的出處
        chapter.model_used = surviving_model(self.plan.model if self.draft.received else original.model_used)
        self.claim.write(
            {"content": chapter.content, "word_count": chapter.word_count,
             "status": chapter.status, "model_used_id": chapter.model_used_id},
            ChapterRevision.Source.AI_PARTIAL,
        )

    def _settle_failure(self) -> bool:
        """結算整筆預扣；回傳這次有沒有實際扣款。"""
        chapter = self.chapter
        for name, hold in self.holds.items():
            if name != "chapter":
                refund(self.user, hold)
        hold = self.holds["chapter"]
        if not self.charged:
            if not refund(self.user, hold):
                raise ReservationClosed
            return False
        settle(
            self.user, hold, self.charged,
            site_text("tx.generate", no=chapter.display_no, title=chapter.title),
            self.plan.model.name,
        )
        return True

    def _close_records(self, total: int, finish: Callable) -> None:
        self.rounds.settle(total, self.draft.chars, self.plan.model.cost_for_chars, finish)

    def _log(self, action: str, description: str, *, succeeded: bool, **details) -> None:
        """串流回傳後的真正結果；middleware 此時早已記完「已啟動」。"""
        log_event(
            request=self.request,
            actor=self.user,
            source=ActivityLog.Source.API,
            category=ActivityLog.Category.AI,
            action=action,
            description=description,
            succeeded=succeeded,
            target_type="chapter",
            target_id=self.chapter.pk,
            target_repr=f"章節 #{self.chapter.pk}",
            details={**self.plan.audit_details(), **details},
        )
