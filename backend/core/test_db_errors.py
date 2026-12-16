"""鎖定衝突的辨認：只認 PostgreSQL 的 SQLSTATE，其他資料庫錯誤照常往外丟。"""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from django.db import OperationalError, connection, transaction
from django.test import SimpleTestCase, TransactionTestCase
from psycopg import errors

from accounts.models import User

from .db_errors import is_lock_conflict
from .testing import lock_conflict


class LockConflictTests(SimpleTestCase):
    def test_deadlock_serialization_and_lock_timeout_are_conflicts(self):
        for cause in (errors.DeadlockDetected, errors.SerializationFailure, errors.LockNotAvailable):
            with self.subTest(cause=cause.__name__):
                self.assertTrue(is_lock_conflict(lock_conflict(cause)))

    def test_other_failures_are_not_conflicts_even_when_the_message_mentions_locks(self):
        for cause in (errors.DiskFull, errors.AdminShutdown, errors.OperationalError):
            with self.subTest(cause=cause.__name__):
                self.assertFalse(is_lock_conflict(lock_conflict(cause)))
        self.assertFalse(is_lock_conflict(OperationalError("database is locked")))


class RealDeadlockTests(TransactionTestCase):
    def test_the_transaction_postgresql_aborts_is_recognised(self):
        first, second = (
            User.objects.create_user(username=f"deadlock-{index}", birth_date="1990-01-01") for index in range(2)
        )
        both_locked = Barrier(2, timeout=10)

        def worker(own, other):
            try:
                with transaction.atomic():
                    User.objects.select_for_update().get(pk=own.pk)
                    both_locked.wait()
                    User.objects.select_for_update().get(pk=other.pk)
                return None
            except OperationalError as error:
                return error
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(worker, first, second), pool.submit(worker, second, first)]
            outcomes = [job.result(timeout=30) for job in jobs]
        aborted = [error for error in outcomes if error is not None]
        self.assertEqual(len(aborted), 1, outcomes)
        self.assertTrue(is_lock_conflict(aborted[0]))
