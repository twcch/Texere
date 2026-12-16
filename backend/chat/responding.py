"""對話回覆的應用服務：原子準備、串流、結算與資源釋放。

API 負責認證與輸入選擇；本模組擁有預扣及回覆權，包含尚未開始迭代就
關閉 response 的情況。串流期間不持有長交易，只在準備與結算時使用 atomic。
"""
import logging
from collections.abc import Callable, Generator
from dataclasses import dataclass, field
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
class ChatReply:
    """擁有回覆權的 iterator；Django 呼叫 close 時處理尚未送出的回覆。"""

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
    # API 層取得的並行名額；回覆結束或關閉時釋放（冪等）。
    release_slot: Callable[[], None] | None = field(default=None, init=False, repr=False)
    _started: bool = field(default=False, init=False)
    _closed: bool = field(default=False, init=False)
    _iterator: Generator[str, None, None] | None = field(default=None, init=False, repr=False)

    def __iter__(self):
        return self

    def __next__(self):
        if self._closed:
            raise StopIteration
        if not self._started:
            self._started = True
            self._iterator = self._stream()
        try:
            return next(self._iterator)
        except StopIteration:
            self._closed = True
            self._release_slot()
            raise

    def _release_slot(self):
        if self.release_slot is not None:
            self.release_slot()

    def close(self):
        """可重複關閉；未開始串流時也須退款、刪除無回覆訊息及釋放回覆權。"""
        if self._closed:
            self._release_slot()
            return
        try:
            if self._started:
                self._iterator.close()
            else:
                with transaction.atomic():
                    self.user_message.delete()
                    self.request.user.settle_credits(self.estimate, 0, "")
                    Conversation.release_response(self.conversation.pk, expected_timestamp=self.claimed_at)
                self.ai_record.disconnected(
                    charged_credits=0, error_type="ClientDisconnected",
                    error_message="回覆開始前連線已關閉，已退還預扣。",
                )
        finally:
            self._closed = True
            self._release_slot()

    def _stream(self) -> Generator[str, None, None]:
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

            try:
                upstream = llm.stream_chat(model.openrouter_id, messages, config, record=ai_record)
                try:
                    for delta in upstream:
                        pieces.append(delta)
                        yield sse({"delta": delta})
                finally:
                    # for 不會轉送 GeneratorExit；明確關閉才不依賴 GC 釋放 HTTP 連線。
                    # 清理失敗只記 log，不能蓋掉模型錯誤或中止下方的斷線結算。
                    try:
                        close = getattr(upstream, "close", None)
                        if close is not None:
                            close()
                    except Exception:
                        logger.exception("Unable to close upstream chat stream")
            except llm.LlmError as exc:
                message, cost, storage_error = keep_reply()
                ai_record.failed(storage_error or exc, charged_credits=cost)
                chat_event(
                    "ai.chat_failed", "AI 對話失敗", succeeded=False,
                    details={
                        "reason": "reply_save_failed" if storage_error else "llm_error",
                        "error_type": type(storage_error or exc).__name__,
                        "partial_chars": count_chars("".join(pieces)),
                        "charged_credits": cost,
                    },
                )
                yield sse({
                    "error": site_text("gen.error_unexpected") if storage_error else llm.llm_error_message(exc),
                    "restore": None if message else question,
                    "message": _message_json(message) if message else None,
                    "balance": user.credits,
                })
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
                message, cost, storage_error = keep_reply()
                ai_record.failed(storage_error or exc, charged_credits=cost)
                chat_event(
                    "ai.chat_failed", "AI 對話發生未預期錯誤", succeeded=False,
                    details={
                        "reason": "reply_save_failed" if storage_error else "unexpected_error",
                        "error_type": type(storage_error or exc).__name__,
                        "charged_credits": cost,
                    },
                )
                yield sse({
                    "error": site_text("gen.error_unexpected"),
                    "restore": None if message else question,
                    "message": _message_json(message) if message else None,
                    "balance": user.credits,
                })
                return

            message, cost, storage_error = keep_reply()
            if storage_error:
                ai_record.failed(storage_error, charged_credits=0)
                chat_event(
                    "ai.chat_failed", "AI 對話保存失敗", succeeded=False,
                    details={
                        "reason": "reply_save_failed",
                        "error_type": type(storage_error).__name__,
                        "charged_credits": 0,
                    },
                )
                yield sse({
                    "error": site_text("gen.error_unexpected"), "restore": question,
                    "message": None, "balance": user.credits,
                })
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
