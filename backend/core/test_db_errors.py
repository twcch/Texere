"""以真實的 SQLite 鎖定與錯誤碼驗證重試判斷。"""
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

from django.contrib.auth.models import Group
from django.db import OperationalError, connection, transaction
from django.test import SimpleTestCase, TransactionTestCase

from .db_errors import is_lock_conflict
from .testing import lock_conflict


class LockConflictTests(SimpleTestCase):
    def test_primary_and_extended_lock_codes(self):
        for code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED,
                     sqlite3.SQLITE_BUSY_SNAPSHOT, sqlite3.SQLITE_LOCKED_SHAREDCACHE):
            with self.subTest(code=code):
                self.assertTrue(is_lock_conflict(lock_conflict(code)))

    def test_other_failures_are_not_conflicts_even_when_the_message_mentions_locks(self):
        for code in (sqlite3.SQLITE_FULL, sqlite3.SQLITE_READONLY, sqlite3.SQLITE_IOERR):
            with self.subTest(code=code):
                self.assertFalse(is_lock_conflict(lock_conflict(code)))
        self.assertFalse(is_lock_conflict(OperationalError("database is locked")))


class RealLockTests(TransactionTestCase):
    def test_other_writer_waits_at_transaction_start(self):
        def worker():
            try:
                with connection.cursor() as cursor:
                    cursor.execute("PRAGMA busy_timeout=50")
                with transaction.atomic():
                    pass
            finally:
                connection.close()

        with ThreadPoolExecutor(1) as pool:
            with transaction.atomic(), self.assertRaises(OperationalError) as raised:
                pool.submit(worker).result(timeout=5)
            self.assertTrue(is_lock_conflict(raised.exception))
            pool.submit(worker).result(timeout=5)

    def test_wal_allows_commits_while_readers_keep_their_snapshot(self):
        with connection.cursor() as cursor:
            if "journal_mode=DELETE" in connection.settings_dict["OPTIONS"]["init_command"]:
                self.skipTest("此環境已停用 WAL")
            self.assertEqual(cursor.execute("PRAGMA journal_mode").fetchone(), ("wal",))
            self.assertEqual(cursor.execute("PRAGMA synchronous").fetchone(), (2,))

        with closing(sqlite3.connect(connection.settings_dict["NAME"])) as reader:
            reader.execute("BEGIN")
            query = "SELECT count(*) FROM auth_group"
            before = reader.execute(query).fetchone()[0]
            with transaction.atomic():
                Group.objects.create(name="committed")
            self.assertEqual(reader.execute(query).fetchone()[0], before)
            reader.commit()
            self.assertEqual(reader.execute(query).fetchone()[0], before + 1)
