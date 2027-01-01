"""AI 生成的並行名額：單一程序內限制同時進行的模型呼叫數。

每一次章節生成或對話都會佔住一條 gunicorn 執行緒直到串流結束（最長 300 秒），
幾位作者同時生成就足以把 16 條執行緒全部卡住，讓所有頁面一起停擺。
這裡以程序內計數器守兩道門：全站總名額與每位會員的名額。gunicorn 維持單一程序
（見 README〈部署〉的注意事項），所以計數器就是全站的真值；改多程序前要換成共用後端。

名額不扣款：被拒絕的請求回 429，沒有搶佔、沒有預扣、沒有稽核記錄鏈。
"""
import secrets
import threading
from collections.abc import Callable
from time import monotonic

from django.conf import settings

RETRY_AFTER_SECONDS = 15
QUEUE_TTL = 40
QUEUE_CAPACITY = 100


class SlotUnavailable(Exception):
    """名額已滿。scope 是 "global"（全站）或 "user"（這位會員）。"""

    def __init__(self, scope: str):
        super().__init__(f"generation slots exhausted ({scope})")
        self.scope = scope
        self.ticket = None


class GenerationSlots:
    """執行緒安全的名額計數器；limit 為 0 表示不限。"""

    def __init__(self, global_limit: int, per_user_limit: int):
        self.global_limit = max(0, int(global_limit))
        self.per_user_limit = max(0, int(per_user_limit))
        self._lock = threading.Lock()
        self._total = 0
        self._by_user: dict = {}
        # queue 只存短期票號、會員、路徑與期限，不保留提示詞或佔用等候中的連線。
        self._waiting = {}

    def _expire(self):
        now = monotonic()
        for token, (_, _, expiry) in list(self._waiting.items()):
            if expiry <= now:
                del self._waiting[token]

    def _full(self, user_id):
        return self.per_user_limit and self._by_user.get(user_id, 0) >= self.per_user_limit

    def _offered(self):
        # 每位會員至多一張票。個人額滿者保留順序，但不擋住其他人的空位。
        eligible = [token for token, (user, _, _) in self._waiting.items() if not self._full(user)]
        return eligible[:max(0, self.global_limit - self._total)] if self.global_limit else eligible

    def _status(self, token):
        return {"token": token, "position": list(self._waiting).index(token) + 1,
                "ready": token in self._offered()}

    def poll(self, user_id, token, *, cancel=False):
        with self._lock:
            self._expire()
            entry = self._waiting.get(token)
            if not entry or entry[0] != user_id:
                return None
            if cancel:
                del self._waiting[token]
                return {"cancelled": True}
            self._waiting[token] = (user_id, entry[1], monotonic() + QUEUE_TTL)
            return self._status(token)

    def waiting(self):
        with self._lock:
            self._expire()
            return len(self._waiting)

    def acquire(self, user_id, *, ticket="", path="") -> Callable[[], None]:
        """取一個名額，回傳可重複呼叫的釋放函式；沒有名額就擲出 SlotUnavailable。"""
        with self._lock:
            self._expire()
            queued = ticket and ticket != "join"
            if queued and self._waiting.get(ticket, ())[:2] != (user_id, path):
                raise SlotUnavailable("expired")
            offered = self._offered()
            full = self.global_limit and self._total + len(offered) >= self.global_limit
            if self._full(user_id) or (full and ticket not in offered):
                error = SlotUnavailable("user" if self._full(user_id) else "global")
                if queued:
                    error.ticket = self._status(ticket)
                elif (ticket == "join" and len(self._waiting) < QUEUE_CAPACITY
                      and all(u != user_id for u, _, _ in self._waiting.values())):
                    token = secrets.token_urlsafe(24)
                    self._waiting[token] = (user_id, path, monotonic() + QUEUE_TTL)
                    error.ticket = self._status(token)
                raise error
            if queued:
                del self._waiting[ticket]
            self._total += 1
            self._by_user[user_id] = self._by_user.get(user_id, 0) + 1
        released = False

        def release():
            nonlocal released
            with self._lock:
                if released:
                    return
                released = True
                self._total -= 1
                remaining = self._by_user.get(user_id, 0) - 1
                if remaining > 0:
                    self._by_user[user_id] = remaining
                else:
                    self._by_user.pop(user_id, None)

        return release

    def active(self, user_id=None) -> int:
        """目前佔用的名額數；指定 user_id 時只算那位會員。"""
        with self._lock:
            return self._total if user_id is None else self._by_user.get(user_id, 0)


slots = GenerationSlots(
    getattr(settings, "AI_MAX_CONCURRENT_GENERATIONS", 12),
    getattr(settings, "AI_MAX_CONCURRENT_GENERATIONS_PER_USER", 2),
)


def acquire_generation_slot(user_id, request=None) -> Callable[[], None]:
    """呼叫端在搶佔與預扣之前取名額，被拒絕的請求才不會留下任何狀態；串流結束或提早失敗時呼叫回傳的函式釋放。"""
    if request is None:
        return slots.acquire(user_id)
    token = request.headers.get("X-Texere-Queue", "")
    if not token and request.content_type == "application/x-www-form-urlencoded":
        token = request.POST.get("ai_queue", "")
    return slots.acquire(user_id, ticket=token, path=request.path_info)


def busy_response(error: SlotUnavailable, **extra):
    """統一的 429 回應，附 Retry-After 讓前端與代理知道多久後再試。"""
    from .api import api_error
    from .texts import site_text

    key = "errors.ai_busy_user" if error.scope == "user" else "errors.ai_busy"
    if error.scope == "expired":
        return api_error("ai_queue_expired", site_text("queue.expired"), 409, **extra)
    if error.ticket:
        extra["queue"] = error.ticket
    response = api_error("ai_busy", site_text(key), 429, **extra)
    response["Retry-After"] = str(RETRY_AFTER_SECONDS)
    return response
