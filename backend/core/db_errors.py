"""辨認 PostgreSQL 的鎖定衝突：交易已整個回滾，稍後重試就可能成功。

只看 SQLSTATE，不比對錯誤文字：伺服器訊息會隨 lc_messages 翻譯，也會隨版本改寫。
連線中斷、磁碟已滿這類 OperationalError 不算，呼叫端要照常往外丟。
"""

LOCK_CONFLICT_SQLSTATES = frozenset({
    "40P01",  # deadlock_detected：互等對方的列鎖，PostgreSQL 選中這筆交易中止
    "40001",  # serialization_failure：REPEATABLE READ 以上的交易讀到的快照已經過期
    "55P03",  # lock_not_available：超過 lock_timeout，或 NOWAIT 拿不到鎖
})


def is_lock_conflict(error: BaseException) -> bool:
    """Django 把 psycopg 的例外包成 OperationalError，原始例外（含 sqlstate）在 __cause__。"""
    return getattr(error.__cause__, "sqlstate", None) in LOCK_CONFLICT_SQLSTATES
