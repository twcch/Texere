"""帳本服務的交易邊界：記帳失敗不能留下單獨的餘額修改。"""
from unittest.mock import patch

from django.test import TestCase

from . import billing
from .models import User


class BillingTransactionTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("billing", credits=100, birth_date="1990-01-01")

    def test_reserve_uses_current_database_balance(self):
        stale = User.objects.get(pk=self.user.pk)
        self.assertTrue(billing.reserve_credits(self.user, 80))
        self.assertFalse(billing.reserve_credits(stale, 80))
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 20)
        self.assertFalse(self.user.transactions.exists())

    def test_failed_ledger_entry_rolls_back_added_credits(self):
        with patch("accounts.billing.CreditTransaction.objects.create", side_effect=RuntimeError("ledger")):
            with self.assertRaises(RuntimeError):
                self.user.add_credits(20, "adjustment")
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 100)

    def test_failed_settlement_does_not_refund_without_a_ledger_entry(self):
        self.user.reserve_credits(20)
        with patch("accounts.billing.CreditTransaction.objects.create", side_effect=RuntimeError("ledger")):
            with self.assertRaises(RuntimeError):
                self.user.settle_credits(20, 5, "reply")
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 80)
        self.user.settle_credits(20, 5, "reply")
        self.assertEqual(self.user.credits, 95)
        self.assertEqual(list(self.user.transactions.values_list("delta", flat=True)), [-5])

