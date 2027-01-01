"""單一 Gunicorn 程序內的有界統計，不保留網址、請求本文、IP 或快取鍵。"""
from collections import Counter, deque
from math import ceil
from threading import Lock
from time import monotonic

from django.core.cache.backends.locmem import LocMemCache

from core.concurrency import slots

_lock = Lock()
_requests = deque(maxlen=10000)
_cache = Counter()
_absent = object()


class MeasuredCache(LocMemCache):
    def get(self, key, default=None, version=None):
        value = super().get(key, _absent, version)
        with _lock:
            _cache["miss" if value is _absent else "hit"] += 1
        return default if value is _absent else value

    def delete(self, key, version=None):
        deleted = super().delete(key, version)
        if deleted:
            with _lock:
                _cache["delete"] += 1
        return deleted


class RequestTiming:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        start = monotonic()
        response = self.get_response(request)
        if request.path_info not in ("/healthz", "/api/ai/queue/") and not request.path_info.startswith("/admin/"):
            end = monotonic()
            member = getattr(getattr(request, "_cached_user", None), "pk", None)
            with _lock:
                _requests.append((end, (end - start) * 1000, response.status_code, member))
        return response


def runtime():
    cutoff = monotonic() - 300
    with _lock:
        while _requests and _requests[0][0] < cutoff:
            _requests.popleft()
        requests = list(_requests)
        hits, misses, deletes = _cache["hit"], _cache["miss"], _cache["delete"]
    times = sorted(row[1] for row in requests)
    n = len(times)
    return {
        "members": len({row[3] for row in requests if row[3]}),
        "requests": n,
        "p95": round(times[ceil(n * .95) - 1], 1) if n else None,
        "errors": round(sum(row[2] >= 500 for row in requests) * 100 / n, 2) if n else None,
        "hit_rate": round(100 * hits / (hits + misses), 1) if hits + misses else None,
        "misses": misses, "deletes": deletes,
        "active": slots.active(), "waiting": slots.waiting(), "limit": slots.global_limit,
    }
