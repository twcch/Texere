"""建立安全、append-only 的活動紀錄。

這個模組刻意不提供「把 request body 全部存下來」的介面。details 會再做一次
敏感鍵遮罩與長度限制，避免日後新增事件時不小心把密碼或 Token 寫進資料庫。
"""
from __future__ import annotations

import ipaddress
import logging
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from django.conf import settings
from django.core.signing import salted_hmac
from django.db import DatabaseError

from .models import ActivityLog

logger = logging.getLogger(__name__)

SENSITIVE_KEY_PARTS = (
    "password",
    "recovery_code",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "authorization",
    "cookie",
    "csrf",
    "session",
    "content",
    "prompt",
    "profile",
    "body",
    "email",
)
MAX_DETAIL_DEPTH = 4
MAX_DETAIL_ITEMS = 50
MAX_DETAIL_STRING = 500


def trusts_proxy_headers() -> bool:
    """站在會覆寫 X-Forwarded-For／X-Request-ID 的反向代理後面時，才採信這兩個標頭。"""
    return bool(getattr(settings, "TRUST_PROXY_HEADERS", False))


def client_ip(request) -> str:
    """請求的來源位址。

    預設只看 REMOTE_ADDR：瀏覽器自己送的 X-Forwarded-For 誰都能偽造，採信它等於讓人
    隨便冒充來源。只有設定 TEXERE_TRUST_PROXY_HEADERS=1（前面有會覆寫該標頭的代理）時，
    才取代理附加的最後一個位址。
    """
    if request is None:
        return ""
    if trusts_proxy_headers():
        forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
        if forwarded:
            return forwarded.rsplit(",", 1)[-1].strip()
    return request.META.get("REMOTE_ADDR", "") or ""


def ensure_request_id(request) -> uuid.UUID:
    """回傳本次 request 的 UUID。

    上游的 X-Request-ID 只在信任代理標頭時採用：否則會員可以自己指定 request_id，
    把別人的活動紀錄與 AI 記錄鏈串到自己這次請求上。
    """
    existing = getattr(request, "activity_request_id", None)
    if isinstance(existing, uuid.UUID):
        return existing
    raw = request.META.get("HTTP_X_REQUEST_ID", "") if trusts_proxy_headers() else ""
    try:
        request_id = uuid.UUID(raw) if raw else uuid.uuid4()
    except (ValueError, AttributeError, TypeError):
        request_id = uuid.uuid4()
    request.activity_request_id = request_id
    return request_id


def set_audit_context(request, **context) -> None:
    """讓 view 以白名單資料補充 middleware 最後要寫入的事件。"""
    current = getattr(request, "activity_context", {})
    current.update({key: value for key, value in context.items() if value is not None})
    request.activity_context = current


def session_fingerprint(request) -> str:
    """單向雜湊 session key；資料庫永遠不保存可用來冒用登入的原值。"""
    try:
        session_key = request.session.session_key
    except (AttributeError, TypeError):
        return ""
    if not session_key:
        return ""
    # salt 沿用舊站名：改掉會讓改名前後的指紋算不出同一個值，既有紀錄就再也串不起來。
    # 它不對外顯示，純粹是雜湊的一部分。
    return salted_hmac("inkloom.activity.session", session_key).hexdigest()[:32]


def masked_ip(request):
    """只保存可供風險判斷的網段，不保存訪客完整 IP。"""
    raw = client_ip(request)
    if not raw:
        return None
    try:
        address = ipaddress.ip_address(raw)
    except ValueError:
        return None
    prefix = 24 if address.version == 4 else 64
    return str(ipaddress.ip_network(f"{address}/{prefix}", strict=False).network_address)


def _is_sensitive_key(key: str) -> bool:
    """欄位名看起來像機密就算數（password、token、secret…）。

    比對前先正規化大小寫與連字號，`API-Key` 與 `api_key` 才會一起被擋下。
    寧可誤遮也不要漏遮：稽核紀錄少一個欄位無妨，多一個密碼是事故。
    """
    normalized = key.lower().replace("-", "_")
    return any(part in normalized for part in SENSITIVE_KEY_PARTS)


def storable_text(value, limit: int | None = None) -> str:
    """資料庫收得下的文字：PostgreSQL 不收空字元與落單的 surrogate，夾帶一個就整筆寫不進去，等於可以躲掉稽核。

    直接拿掉而不換成「?」：欄位名稱要拼回原樣，敏感欄位的遮罩才對得上。
    """
    return str(value).replace("\x00", "").encode("utf-8", "ignore").decode("utf-8")[:limit]


def sanitize_details(value: Any, *, key: str = "", depth: int = 0):
    """把 details 限制成小型 JSON，並對敏感欄位做最後一道遮罩。"""
    if key and _is_sensitive_key(key):
        return "[REDACTED]"
    if depth >= MAX_DETAIL_DEPTH:
        return "[TRUNCATED]"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return storable_text(value, MAX_DETAIL_STRING)
    if isinstance(value, Mapping):
        return _sanitized_mapping(value, depth)
    if isinstance(value, (list, tuple, set)):
        return _sanitized_items(value, depth)
    return storable_text(value, MAX_DETAIL_STRING)


def _sanitized_mapping(value: Mapping, depth: int) -> dict:
    """逐鍵清理；鍵名先洗成存得進去的文字，才拿去比對是不是敏感欄位。"""
    cleaned = {}
    for index, (child_key, child_value) in enumerate(value.items()):
        if index >= MAX_DETAIL_ITEMS:
            cleaned["_truncated"] = True
            break
        child_key = storable_text(child_key, 80)
        cleaned[child_key] = sanitize_details(child_value, key=child_key, depth=depth + 1)
    return cleaned


def _sanitized_items(value, depth: int) -> list:
    """清單只留前 MAX_DETAIL_ITEMS 項，被截掉時在結尾留下標記。"""
    items = list(value)
    cleaned = [sanitize_details(item, depth=depth + 1) for item in items[:MAX_DETAIL_ITEMS]]
    if len(items) > MAX_DETAIL_ITEMS:
        cleaned.append("[TRUNCATED]")
    return cleaned


def signed_in_user(request):
    """發出這個請求的登入會員；匿名訪客回 None。"""
    user = getattr(request, "user", None)
    return user if getattr(user, "is_authenticated", False) else None


def actor_snapshot(actor=None, *, actor_id=None, actor_label="") -> tuple[int | None, str]:
    """（id, 帳號名）。給了 actor 物件就從它取，否則沿用呼叫端已知的值。

    帳號日後被刪掉時，名稱快照讓歷史仍看得出是誰。
    """
    if actor is not None and getattr(actor, "is_authenticated", False):
        actor_id = actor.pk
        actor_label = actor.get_username()
    return actor_id, str(actor_label or "")[:150]


def infer_source(request) -> str:
    """從網址前綴推斷來源：/admin/ 是後台、/api/ 是 API，其餘算前台網頁。"""
    path = getattr(request, "path", "")
    if path.startswith("/admin/"):
        return ActivityLog.Source.ADMIN
    if path.startswith("/api/"):
        return ActivityLog.Source.API
    return ActivityLog.Source.WEB


@dataclass(frozen=True)
class _RequestOrigin:
    """事件發生時的 HTTP 脈絡；排程與背景工作沒有 request，各欄留白。"""

    route_name: str = ""
    method: str = ""
    path: str = ""
    ip_address: str | None = None
    user_agent: str = ""

    @classmethod
    def of(cls, request) -> _RequestOrigin:
        if request is None:
            return cls()
        return cls(
            route_name=getattr(getattr(request, "resolver_match", None), "view_name", "") or "",
            method=getattr(request, "method", ""),
            path=getattr(request, "path", ""),
            ip_address=masked_ip(request),
            user_agent=storable_text(request.META.get("HTTP_USER_AGENT", ""), 300),
        )


def log_event(
    *,
    action: str,
    description: str,
    category: str,
    succeeded: bool = True,
    source: str | None = None,
    request=None,
    actor=None,
    actor_id=None,
    actor_label: str = "",
    request_id=None,
    target_type: str = "",
    target_id: Any = "",
    target_repr: str = "",
    status_code: int | None = None,
    duration_ms: int | None = None,
    details: dict | None = None,
    session_hash: str = "",
) -> ActivityLog | None:
    """寫入一筆活動事件；稽核系統故障時 fail-open，不中斷使用者原操作。"""
    if request is not None:
        request_id = request_id or ensure_request_id(request)
        source = source or infer_source(request)
        if actor is None and actor_id is None:
            actor = signed_in_user(request)
        session_hash = session_hash or session_fingerprint(request)
    else:
        request_id = request_id or uuid.uuid4()
        source = source or ActivityLog.Source.SYSTEM
    origin = _RequestOrigin.of(request)
    actor_id, actor_label = actor_snapshot(actor, actor_id=actor_id, actor_label=actor_label)
    try:
        return ActivityLog.objects.create(
            request_id=request_id,
            actor_id=actor_id,
            actor_label=actor_label,
            category=category,
            action=storable_text(action, 80),
            description=storable_text(description, 255),
            succeeded=bool(succeeded),
            source=source,
            target_type=storable_text(target_type or "", 40),
            target_id=storable_text(target_id or "", 64),
            target_repr=storable_text(target_repr or "", 200),
            route_name=origin.route_name[:150],
            method=origin.method[:10],
            path=storable_text(origin.path, 500),
            status_code=status_code,
            duration_ms=max(0, duration_ms) if duration_ms is not None else None,
            session_fingerprint=session_hash[:32],
            ip_address=origin.ip_address,
            user_agent=origin.user_agent,
            details=sanitize_details(details or {}),
        )
    except DatabaseError:
        # 遷移尚未套用或資料庫暫時寫不進去時，不能讓稽核寫入拖垮主要服務。
        logger.exception("Unable to persist activity log")
    except Exception:
        logger.exception("Unexpected activity logging failure")
    return None
