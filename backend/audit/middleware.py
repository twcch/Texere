"""記錄頁面與 API 操作。一般瀏覽可合併短時間內的重複讀取。

這支 middleware 是活動紀錄的**通用底層**：不認得任何業務語意，只從路由名稱、
HTTP 方法、狀態碼與回應標頭推斷「發生了什麼」。ROUTE_EVENTS 那張表把路由對應到
穩定的事件代碼與中文說明——事件代碼給程式用（統計、篩選），中文說明給人看。

view 想補充只有它才知道的細節（改了哪些欄位、扣了幾點）時，走
audit.services.set_audit_context() 從白名單塞進 details，這裡再一併寫出去。

刻意不做的事：把 request body 整包讀進來或寫出去。密碼、提示詞與小說內文都在 body 裡；
這裡只從表單取寫死的幾個欄位——後台批次動作的名稱、會員中心送的是哪一張表單、
支援方案的編號，以及登入帳號（只留不可還原的指紋）——JSON 本文完全不碰。
要多記一個欄位時照這個做法逐一點名，不要把整份 POST 存進 details。
"""
from __future__ import annotations

import json
import time
from urllib.parse import urlparse

from django.conf import settings
from django.core.cache import caches
from django.core.exceptions import BadRequest, SuspiciousOperation
from django.core.signing import salted_hmac
from django.db import connection
from django.urls import Resolver404, resolve

from core.db_errors import SQLiteWaits

from .models import ActivityLog
from .services import (
    actor_snapshot,
    client_ip,
    ensure_request_id,
    log_event,
    session_fingerprint,
    storable_text,
)

# (分類, 穩定事件代碼, 後台中文說明, 主要對象類型)
ROUTE_EVENTS = {
    ("accounts:login", "GET"): ("auth", "auth.login_viewed", "查看登入頁", "user"),
    ("accounts:logout", "POST"): ("auth", "auth.logged_out", "登出", "user"),
    ("accounts:register", "GET"): ("auth", "auth.register_viewed", "查看註冊頁", "user"),
    ("accounts:account", "GET"): ("account", "account.viewed", "查看會員中心", "user"),
    ("books:home", "GET"): ("navigation", "page.home_viewed", "查看首頁", ""),
    ("books:shelf", "GET"): ("navigation", "page.shelf_viewed", "瀏覽公開書櫃", ""),
    ("books:reader", "GET"): ("book", "book.read", "閱讀作品", "book"),
    ("books:reader_chapter", "GET"): ("book", "book.chapter_read", "閱讀作品章節", "book"),
    ("books:support_packs", "GET"): (
        "billing", "billing.support_packs_viewed", "查看贊助禮包", "",
    ),
    ("books:legacy_plans", "GET"): (
        "billing", "billing.legacy_plans_viewed", "查看舊版方案頁", "",
    ),
    ("books:my_books", "GET"): ("book", "book.library_viewed", "查看我的書櫃", "user"),
    ("books:my_books", "POST"): ("book", "book.created", "建立作品", "book"),
    ("books:new_book", "GET"): ("book", "book.create_form_viewed", "查看新增作品表單", ""),
    ("books:studio", "GET"): ("book", "book.studio_viewed", "進入創作工作台", "book"),
    ("books:story_tools", "GET"): ("book", "book.story_viewed", "查看長篇工具", "book"),
    ("books:story_tools", "POST"): ("book", "book.story_updated", "編輯長篇筆記或寫作設定", "book"),
    ("books:export_book", "GET"): ("book", "book.manuscript_exported", "下載作品稿件", "book"),
    ("books:studio_chapter", "GET"): ("chapter", "chapter.studio_viewed", "編輯章節", "chapter"),
    ("books:buy_support_pack", "POST"): (
        "billing", "billing.support_pack_purchased", "購買贊助禮包", "support_pack",
    ),
    ("payments:order", "GET"): (
        "billing", "billing.payment_order_viewed", "查看付款訂單", "payment_order",
    ),
    ("payments:ecpay_notification", "POST"): (
        "billing", "billing.ecpay_notification_received", "收到綠界付款結果通知", "payment_order",
    ),
    ("payments:ecpay_result", "POST"): (
        "billing", "billing.ecpay_result_received", "付款後由綠界導回", "payment_order",
    ),
    ("payments:ecpay_payment_info", "POST"): (
        "billing", "billing.ecpay_payment_info_received", "收到綠界取號結果", "payment_order",
    ),
    ("api:book_order", "PUT"): ("book", "book.reordered", "調整書櫃順序", ""),
    ("api:book", "PATCH"): ("book", "book.updated", "更新作品設定", "book"),
    ("api:book", "DELETE"): ("book", "book.deleted", "刪除作品", "book"),
    ("api:book_duplicate", "POST"): ("book", "book.duplicated", "複製小說本", "book"),
    ("api:chapter_order", "PUT"): ("chapter", "chapter.reordered", "調整章節順序", "book"),
    ("api:chapter_volumes", "POST"): ("chapter", "chapter.volume_updated", "設定章節分卷", "book"),
    ("api:generation_preview", "POST"): ("ai", "ai.generation_preview", "預覽章節生成用量", "chapter"),
    ("api:story_assist", "POST"): ("ai", "ai.story_assist", "長篇助手估價或生成", "chapter"),
    ("api:character_order", "PUT"): ("book", "character.reordered", "調整角色順序", "book"),
    ("api:book_prompt_suggestions", "POST"): ("ai", "ai.book_prompt_requested", "AI 補全局提示", "book"),
    ("api:book_content", "GET"): ("book", "book.full_content_read", "讀取作品全文", "book"),
    ("api:characters", "POST"): ("book", "character.created", "新增角色", "character"),
    ("api:character", "PATCH"): ("book", "character.updated", "更新角色", "character"),
    ("api:character", "DELETE"): ("book", "character.deleted", "刪除角色", "character"),
    ("api:character_profile_suggestions", "POST"): ("ai", "ai.character_profile_requested", "AI 補角色設定", "character"),
    ("api:chapters", "POST"): ("chapter", "chapter.created", "新增章節", "chapter"),
    ("api:chapter_sync", "GET"): ("chapter", "chapter.synced", "同步章名與正文", "chapter"),
    ("books:generation_tasks", "GET"): ("ai", "ai.tasks_viewed", "查看 AI 任務中心", "user"),
    ("books:inbox_seen", "POST"): ("navigation", "inbox.page_seen", "批次標記章節更新已讀", "user"),
    ("books:discovery_preferences", "POST"): ("account", "account.discovery_preferences", "儲存閱讀偏好", "user"),
    ("api:chapter", "PATCH"): ("chapter", "chapter.updated", "更新章節", "chapter"),
    ("api:chapter", "DELETE"): ("chapter", "chapter.deleted", "刪除章節", "chapter"),
    ("api:prompt_suggestions", "POST"): ("ai", "ai.chapter_prompt_requested", "AI 擬章節提示", "chapter"),
    ("api:generations", "POST"): ("ai", "ai.chapter_generation_started", "啟動章節生成", "chapter"),
    ("api:chat_session", "GET"): ("navigation", "chat.opened", "開啟 AI 對話視窗", ""),
    ("api:conversations", "POST"): ("ai", "chat.conversation_created", "開新 AI 對話", "conversation"),
    ("api:conversation", "GET"): ("ai", "chat.conversation_read", "讀取 AI 對話", "conversation"),
    ("api:conversation", "DELETE"): ("ai", "chat.conversation_deleted", "刪除 AI 對話", "conversation"),
    ("api:conversation_messages", "POST"): ("ai", "chat.message_sent", "送出 AI 對話訊息", "conversation"),
}

# 後台網址結尾: (只是打開來看, 真的送出)。清單頁的 POST 是批次動作或列表編輯，不是瀏覽。
ADMIN_ROUTE_EVENTS = {
    "_changelist": (
        ("admin.list_viewed", "查看後台資料列表"),
        ("admin.list_submitted", "在後台送出資料列表（批次動作或列表編輯）"),
    ),
    "_add": (("admin.add_form_viewed", "在後台查看新增資料"), ("admin.add", "在後台新增資料")),
    "_change": (
        ("admin.change_form_viewed", "在後台查看或修改資料"),
        ("admin.change", "在後台查看或修改資料"),
    ),
    "_delete": (
        ("admin.delete_form_viewed", "在後台查看刪除確認頁"),
        ("admin.delete", "在後台刪除資料"),
    ),
    "_history": (("admin.history_viewed", "查看後台異動歷史"),) * 2,
}

TARGET_KWARGS = {
    "conversation": "conversation_id",
    "character": "character_id",
    "chapter": "chapter_id",
    "book": "book_id",
    "support_pack": "support_pack_id",
    "payment_order": "merchant_trade_no",
}

TARGET_LABELS = {
    "user": "會員",
    "book": "作品",
    "chapter": "章節",
    "character": "角色",
    "support_pack": "贊助禮包",
    "conversation": "AI 對話",
    "payment_order": "付款訂單",
}

# 路由參數只記這些：都是編號與列舉值，不含會員輸入的文字。
LOGGED_ROUTE_PARAMETERS = {
    "book_id", "chapter_id", "character_id", "entry_id", "support_pack_id", "order", "kind", "merchant_trade_no",
}

# 綠界的付款回呼永遠是匿名請求（伺服器對伺服器，或不帶 cookie 的跨站導回），
# 但它們是金流稽核的核心——關掉匿名紀錄時也要照記，偽造的通知尤其要留下來。
ALWAYS_LOGGED_ROUTES = {
    "accounts:login",
    "accounts:register",
    "payments:ecpay_notification",
    "payments:ecpay_result",
    "payments:ecpay_payment_info",
}

# 只合併明確列出的成功讀取，管理、登入、下載、金流、寫入與失敗事件不受影響。
_BROWSE_ROUTES = frozenset({
    "books:home", "books:shelf", "books:author_detail", "books:book_detail",
    "books:reader", "books:reader_chapter", "books:my_books", "books:studio_chapter",
    "api:inbox_summary", "api:reading_progress", "api:chapter_sync",
})


def _browse_key(request, response, actor_id, session_hash):
    if (
        settings.AUDIT_BROWSE_SECONDS <= 0 or "browse" not in settings.CACHES
        or request.method not in ("GET", "HEAD")
        or response.status_code != 200 or request.META.get("QUERY_STRING")
        or getattr(request, "activity_context", None)
        or getattr(getattr(request, "resolver_match", None), "view_name", None) not in _BROWSE_ROUTES
    ):
        return None
    # 未建立 session 的訪客不因記錄而新增 cookie。快取只保留短效指紋。
    visitor = (actor_id, session_hash) if actor_id or session_hash else (
        client_ip(request), request.META.get("HTTP_USER_AGENT", "")[:300],
    )
    return salted_hmac("texere.browse", repr((visitor, request.method, request.path))).hexdigest()


def _identifier_fingerprint(value: str) -> str:
    """把登入時填的帳號／Email 單向雜湊。

    登入失敗也要能追「同一個識別字被試了幾次」，但資料庫不該保存這個原值——
    它常常就是某個真實存在的帳號或信箱。
    """
    value = storable_text(value or "").strip().casefold()
    if not value:
        return ""
    # salt 沿用舊站名，理由同 audit.services.session_fingerprint
    return salted_hmac("inkloom.activity.identifier", value).hexdigest()[:20]


def _response_json(response) -> dict:
    """API 回應的 JSON，用來取出錯誤代碼這類白名單欄位。

    串流回應直接跳過（讀它等於把整段生成吞掉），過大的回應也跳過——
    這裡只想看幾個小欄位，不值得為此解析一份幾百 KB 的 JSON。
    """
    if getattr(response, "streaming", False):
        return {}
    content_type = response.get("Content-Type", "")
    content = getattr(response, "content", b"")
    if "application/json" not in content_type or len(content) > 65_536:
        return {}
    try:
        data = json.loads(content.decode(response.charset or "utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError, AttributeError):
        return {}
    return data if isinstance(data, dict) else {}


def _redirect_kwargs(response) -> dict:
    """從 302 的目的地反解出路由參數。

    「建立作品」這類操作成功後會轉往新資源的網址，新資源的 id 只有在那個網址裡；
    不解出來，紀錄上就只知道「建立成功」而不知道建了哪一筆。
    """
    location = response.get("Location", "")
    if not location:
        return {}
    try:
        return resolve(urlparse(location).path).kwargs
    except Resolver404:
        return {}


def _admin_event(route_name: str, method: str):
    """後台路由每個 model 各有一組，沒有逐條的對應表可查，只能從網址結尾推事件。

    打開新增／修改／刪除的頁面只是「看了一眼」，要和真的送出區分開來，
    否則後台紀錄會被一堆沒有實際異動的事件灌滿。
    """
    for suffix, (viewed, submitted) in ADMIN_ROUTE_EVENTS.items():
        if route_name.endswith(suffix):
            action, description = viewed if method in ("GET", "HEAD") else submitted
            return ActivityLog.Category.ADMIN, action, description, ""
    return ActivityLog.Category.ADMIN, "admin.page_viewed", "使用 Django 後台", ""


def _parameters(request, source: str):
    """request.GET 或 request.POST；讀不出來就當成沒有參數。

    參數過多或表單不是 UTF-8 時，Django 每讀一次都擲例外；這時該做的事可能已經做完，不能連紀錄都留不下。
    """
    try:
        return getattr(request, source)
    except (BadRequest, SuspiciousOperation):
        return {}


class _Exchange:
    """一次請求與它的回應：事件的每一欄都從這兩者推出來。"""

    def __init__(self, request, response):
        self.request = request
        self.response = response
        match = getattr(request, "resolver_match", None)
        self.route_name = getattr(match, "view_name", "") or ""
        self.route_kwargs = dict(getattr(match, "kwargs", {}) or {})
        self.response_data = _response_json(response)

    def as_event(self, *, before_actor_id, after_actor_id) -> dict:
        """整理成 log_event() 要的那組欄位。

        優先序：view 用 set_audit_context() 明講的最大，其次是 ROUTE_EVENTS 的對應，
        都沒有就退回「其他請求」這個泛用分類——寧可粗略，也不要漏記。
        """
        category, action, description, target_type = self._route_event()
        succeeded = self._succeeded(after_actor_id)
        details = self._details(action)
        form_event = self._account_form_event(succeeded)
        if form_event:
            action, description, extra = form_event
            details.update(extra)
        event = {
            "category": category, "action": action, "description": description,
            "succeeded": succeeded, "target_type": target_type, "target_repr": "",
            "target_id": self._target_id(target_type, action, after_actor_id or before_actor_id),
        }
        return self._with_view_context(event, details)

    def _route_event(self):
        """這條路由的 (分類, 事件代碼, 中文說明, 對象類型)；表上沒有的算泛用請求。"""
        method = self.request.method
        if self.route_name.startswith("admin:"):
            return _admin_event(self.route_name, method)
        return ROUTE_EVENTS.get((self.route_name, method), (
            ActivityLog.Category.HTTP, "http.request",
            "瀏覽頁面" if method in ("GET", "HEAD") else "送出請求", "",
        ))

    def _succeeded(self, after_actor_id) -> bool:
        """這次請求算不算成功。

        狀態碼是第一道判斷，但不夠：HTML 表單驗證失敗時 Django 會以 200 重畫表單，
        看起來完全成功。所以非讀取的 HTML 請求以「有沒有轉址」為準——成功才 redirect。
        登入與註冊再加一條：使用者身分真的變了才算數。
        """
        status = self.response.status_code
        if status >= 400:
            return False
        method = self.request.method
        if self.route_name in ("accounts:login", "accounts:register") and method == "POST":
            return after_actor_id is not None and 300 <= status < 400
        if method not in ("GET", "HEAD", "OPTIONS"):
            content_type = self.response.get("Content-Type", "")
            # HTML 表單驗證失敗通常以 200 重畫表單；成功則 redirect。
            if "text/html" in content_type and status == 200:
                return False
        return True

    def _details(self, action) -> dict:
        """每種請求都記的白名單明細：錯誤代碼、查詢參數的名稱（不含值）與路由參數。"""
        details = {}
        error = self.response_data.get("error")
        if isinstance(error, dict) and error.get("code"):
            details["error_code"] = str(error["code"])[:80]
        query = _parameters(self.request, "GET")
        if query:
            details["query_keys"] = sorted(str(key)[:80] for key in query)[:30]
        route_parameters = {
            key: value for key, value in self.route_kwargs.items()
            if key in LOGGED_ROUTE_PARAMETERS
        }
        if route_parameters:
            details["route_parameters"] = route_parameters
        if action == "admin.list_submitted" and self.response.status_code < 400:
            # 執行了哪個批次動作
            posted = _parameters(self.request, "POST")
            details["admin_action"] = posted.get("action", "")[:80]
        return details

    def _account_form_event(self, succeeded):
        """登入、註冊與會員資料表單：同一個網址依結果或表單種類分成不同事件；其他請求回 None。"""
        if self.request.method != "POST":
            return None
        if self.route_name == "accounts:login":
            username = _parameters(self.request, "POST").get("username", "")
            fingerprint = _identifier_fingerprint(username)
            return (
                "auth.login_succeeded" if succeeded else "auth.login_failed",
                "登入成功" if succeeded else "登入失敗",
                {"identifier_fingerprint": fingerprint} if fingerprint else {},
            )
        if self.route_name == "accounts:register":
            if succeeded:
                return "auth.registered", "註冊會員", {}
            return "auth.registration_failed", "註冊失敗", {}
        if self.route_name == "accounts:account":
            form_type = _parameters(self.request, "POST").get("form_type", "")
            if form_type == "password":
                return "account.password_changed", "修改密碼", {"form_type": form_type}
            return "account.profile_updated", "更新會員資料", {"form_type": form_type[:30]}
        return None

    def _target_id(self, target_type, action, actor_id):
        """這次請求的對象：先看路由參數，新建的資源再從回應內容或轉址目的地取得 id。"""
        route_key = TARGET_KWARGS.get(target_type, "")
        if target_type == "user":
            target_id = actor_id or ""
        elif target_type == "support_pack" and self.request.method == "POST":
            posted = _parameters(self.request, "POST")
            target_id = posted.get("support_pack", "") or posted.get("pack", "")
        else:
            target_id = self.route_kwargs.get(route_key, "")
        if not target_id and action.endswith(".created"):
            target_id = (
                self.response_data.get("id", "")
                or _redirect_kwargs(self.response).get(route_key, "")
            )
        return target_id

    def _with_view_context(self, event: dict, details: dict) -> dict:
        """view 明講的欄位蓋過推斷出來的；對象還沒有描述時補上「類型 #編號」。"""
        context = getattr(self.request, "activity_context", {}) or {}
        details.update(context.get("details") or {})
        event.update({key: context[key] for key in event if key in context})
        if not event["target_repr"] and event["target_type"] and event["target_id"]:
            label = TARGET_LABELS.get(event["target_type"], event["target_type"])
            event["target_repr"] = f"{label} #{event['target_id']}"
        return {**event, "details": details}


class ActivityLogMiddleware:
    """記錄操作事件，不讀取 JSON/raw request body。"""

    def __init__(self, get_response):
        """啟動時就把不記錄的路徑前綴算好，每個請求少做一次字串組裝。"""
        self.get_response = get_response
        static_url = getattr(settings, "STATIC_URL", "/static/")
        # /healthz 由監測每分鐘打一次，記下來只會淹沒真正的操作紀錄。
        self.excluded_prefixes = ("/favicon.ico", "/robots.txt", "/healthz", "/api/ai/queue/", f"/{static_url.lstrip('/')}")

    def _should_log(self, request, actor_id) -> bool:
        """這個請求要不要留紀錄。

        靜態檔與 favicon 永遠不記。另外兩類高流量的紀錄（讀取、匿名訪客）
        可用環境變數關掉，但**登入、註冊與綠界付款回呼一律保留**——那是安全稽核的底線，
        不能因為調流量就連帶關掉。
        """
        if request.path == "/admin/operations/live/" and request.method == "GET":
            return False
        if any(request.path.startswith(prefix) for prefix in self.excluded_prefixes):
            return False
        if request.method in ("GET", "HEAD") and not getattr(
            settings, "ACTIVITY_LOG_READS", True
        ):
            return False
        if actor_id is None and not getattr(settings, "ACTIVITY_LOG_ANONYMOUS", True):
            route_name = getattr(getattr(request, "resolver_match", None), "view_name", "")
            return route_name in ALWAYS_LOGGED_ROUTES
        return True

    def __call__(self, request):
        """跑完請求再記錄，並在回應標頭附上 request_id。

        操作者要在前後各取一次：登入是「進來時匿名、出去時已登入」，
        登出剛好相反；只取一次的話這兩種事件都會記成匿名。
        request_id 同時是 AI 呼叫記錄鏈的串接鍵，回給前端方便回報問題。
        """
        started = time.monotonic()
        request_id = ensure_request_id(request)
        before_actor_id, before_actor_label = actor_snapshot(getattr(request, "user", None))
        before_session_hash = session_fingerprint(request)
        # 沿用本次請求原有的稽核寫入，避免遇到鎖時額外開一筆寫入交易。
        waits = SQLiteWaits()
        with connection.execute_wrapper(waits):
            response = self.get_response(request)
        after_actor_id, after_actor_label = actor_snapshot(getattr(request, "user", None))
        actor_id = before_actor_id or after_actor_id
        actor_label = before_actor_label or after_actor_label
        # 沒有登入身分、但 view 確知是替誰辦事的請求（綠界的付款通知）：
        # 由 view 以 set_audit_context(actor=...) 指名，紀錄才歸得到那位會員名下。
        context_actor = (getattr(request, "activity_context", {}) or {}).get("actor")
        if actor_id is None and context_actor is not None:
            actor_id, actor_label = actor_snapshot(context_actor)
        duration_ms = round((time.monotonic() - started) * 1000)

        response["X-Request-ID"] = str(request_id)
        if self._should_log(request, actor_id):
            diagnostics = waits.details()
            key = None if diagnostics else _browse_key(request, response, actor_id, before_session_hash)
            if key and not caches["browse"].add(key, True, settings.AUDIT_BROWSE_SECONDS):
                return response
            event = _Exchange(request, response).as_event(
                before_actor_id=before_actor_id, after_actor_id=after_actor_id,
            )
            event["details"].update(diagnostics)
            activity = log_event(
                request=request,
                actor_id=actor_id,
                actor_label=actor_label,
                request_id=request_id,
                status_code=response.status_code,
                duration_ms=duration_ms,
                session_hash=before_session_hash,
                **event,
            )
            if key and activity is None:
                caches["browse"].delete(key)
        return response
