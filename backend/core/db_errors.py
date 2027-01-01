"""資料庫鎖定衝突的辨認與失效連線的清理。"""
import sqlite3
from time import perf_counter

from django.db import DatabaseError, OperationalError, connection

SLOW_BEGIN_MS = 100


class SQLiteWaits:
    """Django execute_wrapper，只量取得寫入權的耗時與衝突次數，不保留 SQL 或參數。"""

    def __init__(self):
        self.slow = self.longest_ms = self.conflicts = 0

    def __call__(self, execute, sql, params, many, context):
        started = perf_counter() if sql == "BEGIN IMMEDIATE" else None
        try:
            return execute(sql, params, many, context)
        except OperationalError as exc:
            if is_lock_conflict(exc):
                self.conflicts += 1
            raise
        finally:
            if started is not None:
                elapsed = int((perf_counter() - started) * 1000)
                if elapsed >= SLOW_BEGIN_MS:
                    self.slow += 1
                    self.longest_ms = max(self.longest_ms, elapsed)

    def details(self):
        if not (self.conflicts or self.slow):
            return {}
        return {
            "sqlite_slow": self.slow,
            "sqlite_wait_ms": self.longest_ms,
            "sqlite_conflicts": self.conflicts,
        }


def is_lock_conflict(error: BaseException) -> bool:
    """只重試鎖定衝突，磁碟與其他錯誤繼續往外丟。擴充錯誤碼的低八位是主碼。"""
    code = getattr(error.__cause__, "sqlite_errorcode", None)
    return code is not None and (code & 0xFF) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


def drop_lost_connection() -> None:
    """模型串流結束後確認連線仍可用，讓保存與退款能在必要時重連。"""
    if connection.in_atomic_block or connection.connection is None:
        return
    # SQLite 後端的 is_usable() 永遠回傳 True。
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
    except DatabaseError:
        connection.close()
