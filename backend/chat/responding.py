"""對話回覆的應用服務：原子準備、串流、結算與資源釋放。

API 負責認證與輸入選擇；本模組擁有預扣及回覆權，包含尚未開始迭代就
關閉 response 的情況。串流期間不持有長交易，只在準備與結算時使用 atomic。
"""
import logging
from collections.abc import Generator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, NamedTuple

from django.db import transaction
from django.http import HttpRequest
from django.utils import timezone

from accounts.models import CreditReservation
from accounts.reservations import ReservationClosed, refund, renew, reserve, settle
from audit.ai_log import start_call
from audit.models import ActivityLog, AiCallLog
from audit.services import log_event
from books import services as llm
from books.age_access import enforce_book_access
from books.models import Book, LlmModel
from books.utils import count_chars
from core.models import SiteConfiguration
from core.streaming import OwnedEventStream, closing_upstream
from core.streaming import sse_event as sse
from core.texts import site_text

from . import services
from .models import RESPONSE_CLAIM_TIMEOUT, Conversation, Message
from .serializers import message_json

logger = logging.getLogger(__name__)
RENEW_INTERVAL = timedelta(minutes=1)


class ReplyBusy(Exception):
    """另一個請求已取得同一則對話的回覆權。"""


class InsufficientCredits(Exception):
    """目前餘額不足，準備交易必須完整回滾。"""


def remove_abandoned_question(hold: CreditReservation) -> None:
    """隨退款交易移除這筆預扣對應的問題，不能刪到後來接手的對話。"""
    question = Message.objects.filter(
        pk=hold.target_id, role=Message.Role.USER, conversation__owner_id=hold.user_id,
    )
    Conversation.objects.filter(
        pk__in=question.values("conversation_id"),
        responding_at__lte=min(hold.created_at, timezone.now() - timedelta(seconds=RESPONSE_CLAIM_TIMEOUT)),
    ).update(responding_at=None)
    question.delete()


def prepare_reply(
    *, request: HttpRequest, conversation: Conversation, model: LlmModel,
    book: Book | None, question: str, config: SiteConfiguration,
) -> "ChatReply":
    """全部準備成功才交付可迭代回覆；任何準備錯誤都不留下預扣或半則訊息。"""
    user = request.user
    # 舊對話仍有掛書內容，不能以 book=None／換書繞過既有年齡限制。
    for attached in (conversation.book, book):
        if attached:
            enforce_book_access(attached, user)
    estimate = model.estimate_cost(config.chat_estimate_chars)
    with transaction.atomic():
        claimed_at = timezone.now()
        if not Conversation.claim_response(conversation.pk, claimed_at=claimed_at):
            raise ReplyBusy
        user_message = Message.objects.create(
            conversation=conversation, role=Message.Role.USER, content=question,
        )
        hold = reserve(user, estimate, "chat", target_id=user_message.pk)
        if hold is None:
            raise InsufficientCredits
        conversation.name_after(question)
        conversation.book = book
        conversation.model = model
        Conversation.objects.filter(pk=conversation.pk).update(book=book, model=model)
        messages = services.chat_messages(conversation, "")

        # AI 記錄會自行吞掉寫入錯誤。用 savepoint 隔離，避免連帶回滾預扣。
        with transaction.atomic():
            record = start_call(
                request=request, actor=user, purpose=AiCallLog.Purpose.CHAT, model=model,
                target_type="conversation", target_id=conversation.pk,
                target_repr=f"對話 #{conversation.pk}「{conversation.display_title}」",
                estimated_credits=estimate, streaming=True,
            )
        return ChatReply(
            request=request, conversation=conversation, model=model, config=config,
            question=question, messages=messages,
            hold=hold, ai_record=record, claimed_at=claimed_at,
        )


class KeptReply(NamedTuple):
    """已經收到的內容最後留下了什麼。"""

    # 留成 AI 發言的那一則；一個字都沒收到或保存失敗時是 None。
    message: Message | None
    cost: int
    # 連收到的內容都存不下來時的原因；此時預扣已整筆退還。
    storage_error: Exception | None = None


@dataclass
class ChatReply(OwnedEventStream):
    """一次對話回覆的串流，擁有回覆權與預扣；並行名額由 API 層取得後放進 release_slot。

    收場有四種：完成、模型失敗、空回應、使用者中途離開。共同點是先保住已經送到使用者
    眼前的字，再依實際字數計費——那些字他看得到、複製得走，站方的 OpenRouter 額度也已經花掉了。
    """

    request: HttpRequest
    conversation: Conversation
    model: LlmModel
    config: SiteConfiguration
    question: str
    messages: list[dict]
    hold: CreditReservation
    ai_record: Any
    claimed_at: datetime
    _pieces: list[str] = field(default_factory=list, init=False, repr=False)

    def __post_init__(self):
        super().__init__(self._reply, self._withdraw)

    @property
    def user(self):
        return self.request.user

    def _withdraw(self) -> None:
        """還沒開始串流就關閉：退款、刪除無回覆訊息及釋放回覆權。"""
        with transaction.atomic():
            self._retract_question()
            self._release()
        self.ai_record.disconnected(
            charged_credits=0, error_type="ClientDisconnected",
            error_message="回覆開始前連線已關閉，已退還預扣。",
        )

    def _release(self) -> None:
        """只放掉自己這一次的回覆權；逾時後被別的請求接手的不動。"""
        Conversation.release_response(self.conversation.pk, expected_timestamp=self.claimed_at)

    def _renew_if_due(self) -> None:
        """長回覆同時延長預扣和回覆權，已回收或被接手的串流停止送字。"""
        now = timezone.now()
        if now - self.claimed_at < RENEW_INTERVAL:
            return
        with transaction.atomic():
            if not renew(self.hold):
                raise ReservationClosed
            if not Conversation.objects.filter(
                pk=self.conversation.pk, responding_at=self.claimed_at,
            ).update(responding_at=now):
                raise ReplyBusy
        self.claimed_at = now

    def _reply(self) -> Generator[str, None, None]:
        try:
            yield from self._answer()
        finally:
            self._release()

    def _answer(self) -> Generator[str, None, None]:
        """邊收邊吐；收完或收到一半出事，都先留住已收到的內容並結算。"""
        try:
            self._renew_if_due()
            upstream = llm.stream_chat(self.model.openrouter_id, self.messages, self.config, record=self.ai_record)
            with closing_upstream(upstream, logger, "chat"):
                for delta in upstream:
                    self._renew_if_due()
                    self._pieces.append(delta)
                    yield sse({"delta": delta})
        except llm.LlmError as exc:
            yield self._failed(
                self._keep_reply(), exc, "llm_error", "AI 對話失敗", llm.llm_error_message(exc),
                partial_chars=self._received_chars,
            )
            return
        except GeneratorExit:
            self._client_left()
            raise
        except Exception as exc:
            yield self._failed(self._keep_reply(), exc, "unexpected_error", "AI 對話發生未預期錯誤")
            return

        kept = self._keep_reply()
        if kept.storage_error:
            yield self._failed(kept, kept.storage_error, "reply_save_failed", "AI 對話保存失敗")
        elif kept.message is None:
            yield self._empty_response()
        else:
            yield self._completed(kept.message, kept.cost)

    @property
    def _received_chars(self) -> int:
        return count_chars("".join(self._pieces))

    def _keep_reply(self) -> KeptReply:
        """把已經收到的內容留成 AI 的發言並結算。

        收到的每一個字使用者都看得到、複製得走，所以照實計費（上限為預扣）；
        一個字都沒收到就整筆退還，並把會員那句話收回去——否則對話會停在
        一句沒人回的話上，下一次的上下文也跟著髒掉。
        """
        try:
            with transaction.atomic():
                return self._save_reply()
        except ReservationClosed as exc:
            # 逾時退款交易已移除問題。不能再刪訊息、退點或把未扣款的回覆留在對話裡。
            self.user.refresh_from_db(fields=["credits"])
            return KeptReply(None, 0, exc)
        except Exception as exc:
            # 退出失敗的交易後才能退款；正文或帳本未保存時不得留下預扣。
            logger.exception("Unable to preserve chat reply")
            with transaction.atomic():
                self._retract_question()
            return KeptReply(None, 0, exc)

    def _save_reply(self) -> KeptReply:
        reply = "".join(self._pieces).strip()
        if not reply:
            self._retract_question()
            return KeptReply(None, 0)
        conversation, model = self.conversation, self.model
        cost = min(model.cost_for_chars(count_chars(reply)), self.hold.amount)
        message = Message.objects.create(
            conversation=conversation,
            role=Message.Role.ASSISTANT,
            content=reply,
            model_name=model.name,
            charged_credits=cost,
        )
        settle(
            self.user, self.hold, cost, site_text("tx.chat", title=conversation.display_title), model.name,
        )
        conversation.touch()
        return KeptReply(message, cost)

    def _retract_question(self) -> None:
        """沒有回覆可留：收回會員那句話並整筆退還。

        以 QuerySet 刪除，對話已由另一個請求刪除時也不會出錯。
        """
        if refund(self.user, self.hold):
            remove_abandoned_question(self.hold)
        else:
            self.user.refresh_from_db(fields=["credits"])

    def _failed(
        self, kept: KeptReply, exc: Exception, reason: str, description: str, error: str | None = None,
        **details,
    ) -> str:
        """失敗的共同收場：結案 AI 記錄、寫活動紀錄，回傳要推給前端的事件。

        連收到的內容都存不下來時，改以保存失敗為原因。
        """
        if kept.storage_error:
            exc, reason, error = kept.storage_error, "reply_save_failed", None
        if isinstance(exc, ReservationClosed):
            reason, error = "reservation_closed", site_text("gen.reservation_closed")
        self.ai_record.failed(exc, charged_credits=kept.cost)
        self._log(
            "ai.chat_failed", description, succeeded=False,
            reason=reason, error_type=type(exc).__name__, charged_credits=kept.cost, **details,
        )
        message = kept.message
        return sse({
            "error": error or site_text("gen.error_unexpected"),
            "restore": None if message else self.question,
            "message": message_json(message) if message else None,
            "balance": self.user.credits,
        })

    def _client_left(self) -> None:
        """使用者關掉視窗或離開頁面：OpenRouter 的額度已經花掉，照收到的字數計費。"""
        kept = self._keep_reply()
        reason = "client_disconnected"
        if kept.storage_error:
            reason = "reservation_closed" if isinstance(kept.storage_error, ReservationClosed) else "reply_save_failed"
        self.ai_record.disconnected(
            charged_credits=kept.cost,
            error_type="ClientDisconnected",
            error_message=(
                "使用者中途關閉連線，已保留收到的片段。"
                if kept.message else "使用者中途關閉連線，沒有儲存回覆。"
            ),
        )
        self._log(
            "ai.chat_disconnected", "AI 對話中途斷線", succeeded=False,
            reason=reason,
            partial_chars=self._received_chars,
            charged_credits=kept.cost,
        )

    def _empty_response(self) -> str:
        self.ai_record.finish(
            status=AiCallLog.Status.FAILED,
            charged_credits=0,
            error_type="EmptyResponse",
            error_message="模型沒有回傳任何內容。",
        )
        self._log(
            "ai.chat_failed", "AI 對話收到空回應", succeeded=False,
            reason="empty_response", charged_credits=0,
        )
        return sse({
            "error": site_text("gen.error_empty"),
            "restore": self.question,
            "balance": self.user.credits,
        })

    def _completed(self, message: Message, cost: int) -> str:
        output_chars = count_chars(message.content)
        self.ai_record.finish(charged_credits=cost, meta={"result_chars": output_chars})
        self._log(
            "ai.chat_completed", "AI 對話完成", succeeded=True,
            output_chars=output_chars, charged_credits=cost, balance_after=self.user.credits,
        )
        return sse({
            "done": True,
            "message": message_json(message),
            "cost": cost,
            "balance": self.user.credits,
            "title": self.conversation.display_title,
        })

    def _log(self, action: str, description: str, *, succeeded: bool, **details) -> None:
        """把這一次對話的結果寫進活動紀錄；每一種收場方式都有一筆。"""
        conversation = self.conversation
        log_event(
            request=self.request,
            actor=self.user,
            source=ActivityLog.Source.API,
            category=ActivityLog.Category.AI,
            action=action,
            description=description,
            succeeded=succeeded,
            target_type="conversation",
            target_id=conversation.pk,
            target_repr=f"對話 #{conversation.pk}",
            details={"model_id": self.model.pk, "estimated_credits": self.hold.amount, **details},
        )
