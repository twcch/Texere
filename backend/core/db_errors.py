"""資料庫鎖定衝突的辨認與失效連線的清理。"""
import sqlite3

from django.db import DatabaseError, connection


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
