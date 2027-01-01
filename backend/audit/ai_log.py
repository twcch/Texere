"""AI 呼叫記錄鏈。可保留原文，或只記模型、對象、狀態、用量與費用。

用法（API 層開場、服務層填傳輸細節、API 層結案）：

    recorder = start_call(request=request, purpose=..., model=model, ...)
    try:
        raw = services.complete_chat(..., record=recorder)
    except services.LlmError as exc:
        recorder.failed(exc)
        ...
    recorder.finish(charged_credits=cost)

整個模組對呼叫端 **絕不拋例外**：稽核寫入失敗時只記 log，使用者的生成照跑。
"""
from __future__ import annotations

import logging
import time
import uuid
from contextlib import contextmanager
from typing import Any

from django.conf import settings
from django.db import DatabaseError
from django.utils import timezone

from finops.budget import record_charge

from .models import AiCallLog
from .services import ensure_request_id, signed_in_user, storable_text

logger = logging.getLogger(__name__)

# 不論設定填多大，單一欄位最多保存這麼多字，避免異常回應把資料庫撐爆
HARD_CHAR_LIMIT = 1_000_000

# 送出的 payload 裡這些鍵不保存（目前 payload 本來就不含機密，這是防呆）
SECRET_PARAM_KEYS = ("api_key", "apikey", "authorization", "key", "token")


@contextmanager
def _fail_open(database_failure: str):
    """稽核失敗絕不能反過來弄壞正在生成的那一章。

    寫紀錄的任何例外都只留在 log 檔裡，不往上拋——少一筆紀錄是小事，
    因為記帳出錯而讓作者的整章生成中斷是大事。
    """
    try:
        yield
    except DatabaseError:
        logger.exception(database_failure)
    except Exception:
        logger.exception("Unexpected AI call logging failure")


def _limit() -> int:
    """單一欄位的保存上限，取自全站設定。"""
    from core.models import SiteConfiguration

    try:
        value = int(SiteConfiguration.get().ai_log_max_chars or 0)
    except Exception:
        return HARD_CHAR_LIMIT
    if value <= 0:
        return HARD_CHAR_LIMIT
    return min(value, HARD_CHAR_LIMIT)


def logging_enabled() -> bool:
    """現在要不要記錄。全站設定的總開關，關掉就整條記錄鏈都不落地。"""
    from core.models import SiteConfiguration

    try:
        return bool(SiteConfiguration.get().ai_log_enabled)
    except Exception:
        # 設定讀不到（例如遷移尚未套用）時不記錄，寧可少一筆也不要擋住生成
        return False


def _clip(text: str, limit: int) -> tuple[str, bool]:
    """截到上限，回傳（截好的文字, 有沒有截到）。

    截斷處留一行明說，看紀錄的人才不會把「被切掉」誤判成「模型只吐了這麼多」。
    """
    text = storable_text(text or "")
    if len(text) <= limit:
        return text, False
    return text[:limit] + "\n…〔已達保存上限，內容截斷〕", True


def _clean_messages(messages, limit: int) -> tuple[list[dict], int, bool]:
    """把 messages 原文收下來，只做長度上限與形狀正規化。

    limit 是整組訊息的總額度：逐則收，額度用完的後續訊息只留標記。
    total 回報的是**未截斷前**的真實字數。
    """
    cleaned, total, used, truncated = [], 0, 0, False
    for message in list(messages or []):
        if not isinstance(message, dict):
            continue
        content = str(message.get("content", ""))
        total += len(content)
        content, clipped = _clip(content, max(0, limit - used))
        used += len(content)
        truncated = truncated or clipped
        cleaned.append({"role": str(message.get("role", ""))[:20], "content": content})
    return cleaned, total, truncated


def _clean_params(payload: dict) -> dict:
    """送出的參數，去掉 messages（另存一欄）與任何看起來像機密的鍵。"""
    return {
        key: value
        for key, value in (payload or {}).items()
        # messages 另存一欄；機密鍵一律不落地
        if key != "messages" and key.lower() not in SECRET_PARAM_KEYS
    }


class _NullRecorder:
    """不保存稽核內容，仍會回填獨立風控收據的實扣點數。"""

    log = None
    enabled = False

    billing_actor_id = None

    def __init__(self, actor_id):
        self.billing_actor_id = actor_id

    def _ignore(self, *args, **kwargs) -> None:
        """不記錄時什麼都不做。"""

    request_sent = append_delta = response_received = _ignore

    def finish(self, *, charged_credits=None, **kwargs):
        record_charge(self, charged_credits)

    def failed(self, exc, **kwargs):
        self.finish(**kwargs)

    disconnected = finish


class AiCallRecorder:
    """一次 AI 呼叫的記錄。建立時先落地「送出什麼」，結束時補上「收回什麼」。

    request_sent／append_delta／response_received 由服務層在傳輸途中填入，
    failed／disconnected／finish 由 API 層結案。
    """

    enabled = True
    billing_actor_id = None

    def __init__(self, log: AiCallLog):
        """收下已經落地的那一列，並開始計時。

        計時用 monotonic 而不是牆上時鐘：中途校時也不會算出負的耗時。
        """
        self.log = log
        self.billing_actor_id = log.actor_id
        self._started = time.monotonic()
        self._pieces: list[str] = []
        self._chunks = 0
        self._meta: dict = {}
        self._http_status: int | None = None
        self._closed = False
        self._keep_content = settings.AI_LOG_CONTENT
        self._has_output = False

    def request_sent(self, *, endpoint: str = "", payload: dict | None = None,
                     streaming: bool | None = None) -> None:
        """真正送出 HTTP 請求的當下，補上傳輸細節。"""
        with _fail_open("Unable to persist AI call log"):
            if not self._keep_content:
                # 避免儲存或複製原文。統計與結案一併寫入，省去一次更新。
                if payload is not None:
                    messages = [m for m in payload.get("messages") or [] if isinstance(m, dict)]
                    self.log.message_count = len(messages)
                    self.log.prompt_chars = sum(len(str(m.get("content", ""))) for m in messages)
                if streaming is not None:
                    self.log.streaming = bool(streaming)
                return
            limit = _limit()
            fields = []
            if endpoint:
                self.log.endpoint = endpoint[:300]
                fields.append("endpoint")
            if payload is not None:
                messages, total, truncated = _clean_messages(payload.get("messages"), limit)
                self.log.request_messages = messages
                self.log.request_params = _clean_params(payload)
                self.log.prompt_chars = total
                self.log.message_count = len(messages)
                self.log.truncated = self.log.truncated or truncated
                fields += [
                    "request_messages", "request_params",
                    "prompt_chars", "message_count", "truncated",
                ]
            if streaming is not None:
                self.log.streaming = bool(streaming)
                fields.append("streaming")
            if fields:
                self.log.save(update_fields=fields)
            if payload is not None:
                # 提示已經落地就從實例拿掉：Django 會當成延遲欄位，結案的 save() 不再把數萬字重寫一次。
                # 上面若沒寫成功就走不到這裡，結案時仍會整份補存。
                del self.log.request_messages

    def append_delta(self, delta: str) -> None:
        """串流逐段累積；不立刻寫入資料庫，結案時一次存。"""
        if self._keep_content:
            self._pieces.append(str(delta))
        else:
            self.log.response_chars += len(delta)
            self._has_output = self._has_output or bool(delta.strip())
        self._chunks += 1

    def response_received(self, *, text: str | None = None, meta: dict | None = None,
                          http_status: int | None = None) -> None:
        """一次性呼叫收到完整回應，或串流收完之後。只放進記憶體，finish() 才落地。"""
        if text is not None:
            if self._keep_content:
                self._pieces = [str(text)]
            else:
                self.log.response_chars = len(text)
                self._has_output = bool(text.strip())
        if meta:
            if self._keep_content:
                self._meta.update(meta)
            elif isinstance(meta.get("usage"), dict):
                # 供應商自訂欄位、錯誤描述與 finish 原因都可能夾帶原文。
                for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
                    count = meta["usage"].get(key)
                    if type(count) is int and count >= 0:
                        self._meta.setdefault("usage", {})[key] = count
        if http_status is not None:
            self._http_status = http_status

    def failed(self, exc: BaseException | str, *, http_status: int | None = None,
               charged_credits: int | None = None) -> None:
        """以失敗結案；已交付的有效片段仍保存實扣費用。"""
        error_type = type(exc).__name__ if isinstance(exc, BaseException) else "Error"
        self.finish(
            status=AiCallLog.Status.FAILED,
            error_type=error_type,
            error_message=str(exc),
            http_status=http_status,
            charged_credits=charged_credits,
        )

    def disconnected(self, **kwargs) -> None:
        """以「中途斷線」結案：使用者關了視窗，但收到的字仍照實計費。"""
        self.finish(status=AiCallLog.Status.DISCONNECTED, **kwargs)

    def finish(self, *, status: str | None = None, charged_credits: int | None = None,
               estimated_credits: int | None = None, error_type: str = "",
               error_message: str = "", http_status: int | None = None,
               meta: dict | None = None, response_text: str | None = None) -> None:
        """寫回「收回什麼」並結案。重複呼叫只有第一次生效。"""
        if self._closed:
            return
        self._closed = True
        record_charge(self, charged_credits)
        with _fail_open("Unable to persist AI call log"):
            self.response_received(text=response_text, meta=meta)
            self.log.stream_chunks = self._chunks
            if self._keep_content:
                body = "".join(self._pieces)
                self._set_response(body, _limit())
                self._has_output = bool(body.strip())
            else:
                self.log.response_meta = {"content_saved": False, **self._meta}
            self.log.status = status or (
                AiCallLog.Status.SUCCEEDED if self._has_output else AiCallLog.Status.FAILED
            )
            if error_type:
                self.log.error_type = error_type[:80]
            if error_message and self._keep_content:
                self.log.error_message = storable_text(error_message, 2000)
            code = http_status if http_status is not None else self._http_status
            if code is not None:
                self.log.http_status = code
            if estimated_credits is not None:
                self.log.estimated_credits = max(0, int(estimated_credits))
            if charged_credits is not None:
                self.log.charged_credits = max(0, int(charged_credits))
            self.log.finished_at = timezone.now()
            self.log.duration_ms = int((time.monotonic() - self._started) * 1000)
            self.log.save()

    def _set_response(self, body: str, limit: int) -> None:
        """收回的原文截到保存上限；真實字數、分段數與中繼資料照實記。"""
        clipped, truncated = _clip(body, limit)
        self.log.response_text = clipped
        self.log.response_chars = len(body)
        self.log.truncated = self.log.truncated or truncated
        if self._meta:
            self.log.response_meta = self._meta


def _acting_user(request, actor) -> tuple[int | None, str]:
    """這次呼叫記在誰名下：呼叫端指名的 actor 優先，沒有才看發出請求的登入會員。"""
    if actor is None and request is not None:
        actor = signed_in_user(request)
    actor_id = actor.pk if getattr(actor, "is_authenticated", False) else None
    actor_label = actor.get_username() if actor_id else ""
    return actor_id, actor_label


def start_call(
    *,
    purpose: str,
    request=None,
    actor=None,
    model=None,
    model_ref: str = "",
    target_type: str = "",
    target_id: Any = "",
    target_repr: str = "",
    estimated_credits: int | None = None,
    streaming: bool = False,
    provider: str = "openrouter",
) -> AiCallRecorder | _NullRecorder:
    """開一筆 AI 呼叫記錄；回傳的 recorder 之後用來補上回應與結果。

    先落地一筆 pending，就算行程中途被砍，「送出過什麼」仍留得住。
    """
    # 關閉內容稽核時仍須執行每人額度及模型預算檢查。
    actor_id = None
    with _fail_open("Unable to open AI call log"):
        actor_id, actor_label = _acting_user(request, actor)
        if not logging_enabled():
            return _NullRecorder(actor_id)
        log = AiCallLog.objects.create(
            request_id=ensure_request_id(request) if request is not None else uuid.uuid4(),
            actor_id=actor_id,
            actor_label=str(actor_label)[:150],
            purpose=purpose,
            status=AiCallLog.Status.PENDING,
            target_type=str(target_type or "")[:40],
            target_id=str(target_id or "")[:64],
            target_repr=str(target_repr or "")[:200] if settings.AI_LOG_CONTENT else "",
            response_meta={} if settings.AI_LOG_CONTENT else {"content_saved": False},
            provider=provider[:40],
            model_ref=str(model_ref or getattr(model, "openrouter_id", ""))[:100],
            model_name=str(getattr(model, "name", ""))[:60],
            model_pk=getattr(model, "pk", None),
            streaming=bool(streaming),
            estimated_credits=(
                max(0, int(estimated_credits)) if estimated_credits is not None else None
            ),
        )
        return AiCallRecorder(log)
    return _NullRecorder(actor_id)
