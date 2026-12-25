"""綠界查詢時段：正式環境用檔案快取，同時來搶也只有一個佔得到。"""
from concurrent.futures import ThreadPoolExecutor
from tempfile import TemporaryDirectory
from threading import Barrier

from django.conf import settings
from django.core.cache import caches
from django.db import connection
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from .services import _claim_query_slot

CONTENDERS = 4


class QuerySlotTests(TransactionTestCase):
    def test_simultaneous_claims_have_exactly_one_winner(self):
        folder = self.enterContext(TemporaryDirectory())
        file_cache = {"BACKEND": "django.core.cache.backends.filebased.FileBasedCache", "LOCATION": folder}
        self.enterContext(override_settings(CACHES={**settings.CACHES, "payments": file_cache}))
        barrier = Barrier(CONTENDERS)

        def claim(_):
            barrier.wait()
            try:
                return _claim_query_slot(timezone.now())
            finally:
                connection.close()

        with ThreadPoolExecutor(CONTENDERS) as pool:
            for _ in range(20):
                caches["payments"].clear()
                self.assertEqual(sum(pool.map(claim, range(CONTENDERS))), 1)
