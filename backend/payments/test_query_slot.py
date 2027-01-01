"""綠界查詢時段與付款回呼在不同 SQLite 連線間的互斥。"""
from concurrent.futures import ThreadPoolExecutor
from tempfile import TemporaryDirectory
from threading import Barrier

from django.conf import settings
from django.core.cache import cache, caches
from django.db import connection, transaction
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from accounts.models import SupportPack, SupportPackPurchase, User

from .models import PaymentOrder
from .services import _claim_query_slot, apply_payment_result, create_order
from .tests import CONFIG, notice

CONTENDERS = 4


class QuerySlotTests(TransactionTestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        file_cache = {"BACKEND": "django.core.cache.backends.filebased.FileBasedCache", "LOCATION": folder}
        self.enterContext(override_settings(CACHES={**settings.CACHES, "payments": file_cache}))

    def test_simultaneous_claims_have_exactly_one_winner(self):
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

    def test_a_busy_database_defers_the_query_without_using_the_slot(self):
        def claim_without_waiting():
            try:
                with connection.cursor() as cursor:
                    cursor.execute("PRAGMA busy_timeout = 0")
                return _claim_query_slot(timezone.now())
            finally:
                connection.close()

        with ThreadPoolExecutor(1) as pool, transaction.atomic():
            self.assertFalse(pool.submit(claim_without_waiting).result(timeout=10))
        self.assertTrue(_claim_query_slot(timezone.now()))


class ConcurrentNotificationTests(TransactionTestCase):
    def test_simultaneous_notifications_for_the_same_order_credit_once(self):
        cache.clear()
        self.addCleanup(cache.clear)
        buyer = User.objects.create_user("concurrent-payer", birth_date="1990-01-01")
        pack = SupportPack.objects.create(name="回呼測試", credits=500, price_twd=120)
        order = create_order(user=buyer, support_pack=pack, config=CONFIG)
        fields = notice(order)
        barrier = Barrier(CONTENDERS)

        def settle(_):
            try:
                barrier.wait(timeout=10)
                return apply_payment_result(order, fields, config=CONFIG).credited
            finally:
                connection.close()

        with ThreadPoolExecutor(CONTENDERS) as pool:
            self.assertEqual(sum(pool.map(settle, range(CONTENDERS))), 1)
        order.refresh_from_db()
        buyer.refresh_from_db()
        self.assertEqual(order.status, PaymentOrder.Status.PAID)
        self.assertEqual(buyer.credits, pack.credits)
        self.assertEqual(buyer.transactions.count(), 1)
        self.assertEqual(SupportPackPurchase.objects.get().pk, order.purchase_id)
