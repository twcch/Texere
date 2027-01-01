"""首頁集合的版本化快取。

只快取作品 ID 與計數的快照，不快取 Book 物件：讀取時以當下的公開、作者啟用與年齡條件重新查出作品，
快取過期前失去資格的作品就不會出現。作品、章節發布、分類與會員啟用狀態的變動會更新本行程的版本號。
其他行程（如排程發布）的變動會在 TTL（settings.CATALOG_CACHE_SECONDS）到期後的首次讀取時反映。
"""
from time import time_ns

from django.conf import settings
from django.core.cache import cache
from django.db import DEFAULT_DB_ALIAS, connections, transaction

VERSION_KEY = "books.catalog.version"


def cache_seconds() -> int:
    return int(getattr(settings, "CATALOG_CACHE_SECONDS", 0) or 0)


def snapshots_enabled() -> bool:
    """交易內的讀取可能看到未提交資料，必須完全略過共用快照。"""
    return cache_seconds() > 0 and not connections[DEFAULT_DB_ALIAS].in_atomic_block


def catalog_version() -> int:
    value = cache.get(VERSION_KEY)
    if value is None:
        # 版本鍵可能比快照先被淘汰，不能從 1 重用仍存活的舊快照。
        value = time_ns()
        cache.add(VERSION_KEY, value, None)
        value = cache.get(VERSION_KEY) or value
    return int(value)


def _increment_version() -> None:
    try:
        cache.incr(VERSION_KEY)
    except ValueError:
        cache.add(VERSION_KEY, time_ns(), None)


def bump_catalog_version(*, using=DEFAULT_DB_ALIAS) -> None:
    """立即失效，提交後再失效，清掉其他連線在提交前重建的舊資料。"""
    _increment_version()
    if connections[using].in_atomic_block:
        transaction.on_commit(_increment_version, using=using)


def _key(name: str, version=None) -> str:
    return f"books.catalog:{catalog_version() if version is None else version}:{name}"


def get_snapshot(name: str, *, version=None):
    """快取停用（秒數 0）時一律回 None，讓呼叫端走原本的完整查詢。"""
    if not snapshots_enabled():
        return None
    return cache.get(_key(name, version))


def set_snapshot(name: str, value, *, version=None) -> None:
    if not snapshots_enabled():
        return
    cache.set(_key(name, version), value, cache_seconds())
