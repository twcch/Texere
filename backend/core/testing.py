"""測試共用工具；正式程式不匯入這個模組。"""
from contextlib import ExitStack, contextmanager
from unittest import mock

from django.db import OperationalError, connections
from psycopg import errors


@contextmanager
def keep_database_connection():
    """測試直接呼叫 ``response.close()`` 模擬讀者斷線時，保住測試交易所在的資料庫連線。

    回應關閉會送出 request_finished，Django 掛在上面的 close_old_connections 發現連線還在
    TestCase 的交易裡，就會把連線關掉，之後的查詢得到「the connection is closed」。Django 的測試 client
    自己關閉回應時同樣會先卸下這個處理器（見 django.test.client）；這裡讓它在測試期間不關連線。

    用法：在 ``setUp`` 開頭呼叫 ``self.enterContext(keep_database_connection())``。
    """
    with ExitStack() as stack:
        for connection in connections.all():
            stack.enter_context(mock.patch.object(connection, "close_if_unusable_or_obsolete"))
        yield


def lock_conflict(cause=errors.DeadlockDetected) -> OperationalError:
    """和 Django 包裝 psycopg 例外的結果相同：外層是 OperationalError，原始例外（含 sqlstate）在 __cause__。"""
    error = OperationalError("lock conflict")
    error.__cause__ = cause("lock conflict")
    return error
