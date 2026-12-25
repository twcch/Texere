"""對話回覆的應用服務：原子準備、串流、結算與資源釋放。

API 負責認證與輸入選擇；本模組擁有預扣及回覆權，包含尚未開始迭代就
關閉 response 的情況。串流期間不持有長交易，只在準備與結算時使用 atomic。
"""
import logging
from collections.abc import Generator
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from django.db import transaction
from django.http import HttpRequest
from django.utils import timezone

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
from .models import Conversation, Message
from .serializers import message_json as _message_json

logger = logging.getLogger(__name__)


class ReplyBusy(Exception):
    """另一個請求已取得同一則對話的回覆權。"""


class InsufficientCredits(Exception):
    """目前餘額不足，準備交易必須完整回滾。"""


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
        if not user.reserve_credits(estimate):
            raise InsufficientCredits
        user_message = Message.objects.create(
            conversation=conversation, role=Message.Role.USER, content=question,
        )
        conversation.name_after(question)
        conversation.book = book
        conversation.model = model
        Conversation.objects.filter(pk=conversation.pk).update(book=book, model=model)
        messages = services.chat_messages(conversation, "")

    record = start_call(
        request=request, actor=user, purpose=AiCallLog.Purpose.CHAT, model=model,
        target_type="conversation", target_id=conversation.pk,
        target_repr=f"對話 #{conversation.pk}「{conversation.display_title}」",
        estimated_credits=estimate, streaming=True,
    )
    return ChatReply(
        request=request, conversation=conversation, model=model, config=config,
        question=question, messages=messages, user_message=user_message,
        estimate=estimate, ai_record=record,
        claimed_at=claimed_at,
    )


@dataclass
class ChatReply(OwnedEventStream):
    """一次對話回覆的串流，擁有回覆權與預扣；並行名額由 API 層取得後放進 release_slot。"""

    request: HttpRequest
    conversation: Conversation
    model: LlmModel
    config: SiteConfiguration
    question: str
    messages: list[dict]
    user_message: Message
    estimate: int
    ai_record: Any
    claimed_at: datetime

    def __post_init__(self):
        super().__init__(self._reply, self._withdraw)

    def _withdraw(self):
        """還沒開始串流就關閉：退款、刪除無回覆訊息及釋放回覆權。"""
        with transaction.atomic():
            self.user_message.delete()
            self.request.user.settle_credits(self.estimate, 0, "")
            Conversation.release_response(self.conversation.pk, expected_timestamp=self.claimed_at)
        self.ai_record.disconnected(
            charged_credits=0, error_type="ClientDisconnected",
            error_message="回覆開始前連線已關閉，已退還預扣。",
        )

    def _reply(self) -> Generator[str, None, None]:
        # 這些依賴只屬於本次回覆；相鄰對話無法共享訊息或計費狀態。
        request, conversation = self.request, self.conversation
        user, model, config = request.user, self.model, self.config
        question, messages = self.question, self.messages
        user_message, estimate = self.user_message, self.estimate
        ai_record = self.ai_record

        def chat_event(action, description, *, succeeded, details):
            """把這一次對話的結果寫進活動紀錄；每一種收場方式都有一筆。"""
            log_event(
                request=request,
                actor=user,
                source=ActivityLog.Source.API,
                category=ActivityLog.Category.AI,
                action=action,
                description=description,
                succeeded=succeeded,
                target_type="conversation",
                target_id=conversation.pk,
                target_repr=f"對話 #{conversation.pk}",
                details={"model_id": model.pk, "estimated_credits": estimate, **details},
            )

        def event_stream():
            """串流本體：邊收邊吐，收完（或收到一半出事）都要結算。

            四種收場方式各自對應一個 except 分支，共同點是先 keep_reply() 保住已經
            送到使用者眼前的字，再依實際字數計費——那些字他看得到、複製得走，
            站方的 OpenRouter 額度也已經花掉了。
            """
            pieces = []

            def keep_reply() -> tuple[Message | None, int, Exception | None]:
                """把已經收到的內容留成 AI 的發言並結算。

                收到的每一個字使用者都看得到、複製得走，所以照實計費（上限為預扣）；
                一個字都沒收到就整筆退還，並把會員那句話收回去——否則對話會停在
                一句沒人回的話上，下一次的上下文也跟著髒掉。
                """
                try:
                    with transaction.atomic():
                        reply = "".join(pieces).strip()
                        if not reply:
                            Message.objects.filter(pk=user_message.pk).delete()
                            user.settle_credits(estimate, 0, "")
                            return None, 0, None
                        cost = min(model.cost_for_chars(count_chars(reply)), estimate)
                        message = Message.objects.create(
                            conversation=conversation,
                            role=Message.Role.ASSISTANT,
                            content=reply,
                            model_name=model.name,
                            charged_credits=cost,
                        )
                        user.settle_credits(
                            estimate, cost, site_text("tx.chat", title=conversation.display_title), model.name,
                        )
                        conversation.touch()
                        return message, cost, None
                except Exception as exc:
                    # 退出失敗的交易後才能退款；正文或帳本未保存時不得留下預扣。
                    # 以 QuerySet 刪除也涵蓋對話已由另一個請求刪除的情況。
                    logger.exception("Unable to preserve chat reply")
                    with transaction.atomic():
                        Message.objects.filter(pk=user_message.pk).delete()
                        user.settle_credits(estimate, 0, "")
                    return None, 0, exc

            def reply_failed(saved, exc, reason, description, error=None, **details) -> str:
                """失敗的共同收場：結案 AI 記錄、寫活動紀錄，回傳要推給前端的事件。

                saved 是 keep_reply() 的結果；連收到的內容都存不下來時，改以保存失敗為原因。
                """
                message, cost, storage_error = saved
                if storage_error:
                    exc, reason, error = storage_error, "reply_save_failed", None
                ai_record.failed(exc, charged_credits=cost)
                chat_event(
                    "ai.chat_failed", description, succeeded=False,
                    details={"reason": reason, "error_type": type(exc).__name__, "charged_credits": cost, **details},
                )
                return sse({
                    "error": error or site_text("gen.error_unexpected"),
                    "restore": None if message else question,
                    "message": _message_json(message) if message else None,
                    "balance": user.credits,
                })

            try:
                upstream = llm.stream_chat(model.openrouter_id, messages, config, record=ai_record)
                with closing_upstream(upstream, logger, "chat"):
                    for delta in upstream:
                        pieces.append(delta)
                        yield sse({"delta": delta})
            except llm.LlmError as exc:
                yield reply_failed(
                    keep_reply(), exc, "llm_error", "AI 對話失敗", llm.llm_error_message(exc),
                    partial_chars=count_chars("".join(pieces)),
                )
                return
            except GeneratorExit:
                # 使用者關掉視窗或離開頁面：OpenRouter 的額度已經花掉，照收到的字數計費
                message, cost, storage_error = keep_reply()
                ai_record.disconnected(
                    charged_credits=cost,
                    error_type="ClientDisconnected",
                    error_message="使用者中途關閉連線，已保留收到的片段。",
                )
                chat_event(
                    "ai.chat_disconnected", "AI 對話中途斷線", succeeded=False,
                    details={
                        "reason": "reply_save_failed" if storage_error else "client_disconnected",
                        "partial_chars": count_chars("".join(pieces)),
                        "charged_credits": cost,
                    },
                )
                raise
            except Exception as exc:
                yield reply_failed(keep_reply(), exc, "unexpected_error", "AI 對話發生未預期錯誤")
                return

            saved = keep_reply()
            message, cost, storage_error = saved
            if storage_error:
                yield reply_failed(saved, storage_error, "reply_save_failed", "AI 對話保存失敗")
                return
            if message is None:
                ai_record.finish(
                    status=AiCallLog.Status.FAILED,
                    charged_credits=0,
                    error_type="EmptyResponse",
                    error_message="模型沒有回傳任何內容。",
                )
                chat_event(
                    "ai.chat_failed", "AI 對話收到空回應", succeeded=False,
                    details={"reason": "empty_response", "charged_credits": 0},
                )
                yield sse({
                    "error": site_text("gen.error_empty"),
                    "restore": question,
                    "balance": user.credits,
                })
                return
            ai_record.finish(charged_credits=cost, meta={"result_chars": count_chars(message.content)})
            chat_event(
                "ai.chat_completed", "AI 對話完成", succeeded=True,
                details={
                    "output_chars": count_chars(message.content),
                    "charged_credits": cost,
                    "balance_after": user.credits,
                },
            )
            yield sse({
                "done": True,
                "message": _message_json(message),
                "cost": cost,
                "balance": user.credits,
                "title": conversation.display_title,
            })

        try:
            yield from event_stream()
        finally:
            Conversation.release_response(conversation.pk, expected_timestamp=self.claimed_at)
