"""排程只補查正式站目前特店的舊單，所有網路呼叫均以測試回應取代。"""
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import override_settings
from django.utils import timezone

from audit.models import ActivityLog

from .ecpay import EcpayError
from .models import PaymentOrder
from .tests import PaymentTestCase

LIVE = {"environment": "production", "merchant_id": "mock-live"}


@override_settings(
    DEBUG=False, ECPAY_ENABLED=True, ECPAY_ENVIRONMENT="production",
    ECPAY_MERCHANT_ID="mock-live", ECPAY_HASH_KEY="mock-key", ECPAY_HASH_IV="mock-iv",
    ECPAY_ACCEPT_SIMULATED_PAYMENTS=False,
)
class ScheduledReconciliationTests(PaymentTestCase):
    def setUp(self):
        super().setUp()
        self.query = self.enterContext(patch("payments.ecpay.query_trade_info"))
        self.older = timezone.now() - timedelta(minutes=20)

    def scheduled(self, *options):
        output = StringIO()
        call_command("reconcile_payment_orders", "--scheduled", *options, stdout=output, stderr=output)
        return output.getvalue()

    def test_debug_stage_disabled_simulated_and_dry_run_never_contact_provider(self):
        self.order(**LIVE, created_at=self.older)
        for settings in ({"DEBUG": True}, {"ECPAY_ENVIRONMENT": "stage"}, {"ECPAY_ENABLED": False}):
            with self.subTest(settings=settings), override_settings(**settings):
                self.assertIn("略過", self.scheduled())
        with override_settings(ECPAY_ACCEPT_SIMULATED_PAYMENTS=True), self.assertRaises(CommandError):
            self.scheduled()
        self.assertIn("共 1 筆", self.scheduled("--dry-run"))
        self.query.assert_not_called()
        self.assertFalse(ActivityLog.objects.filter(action="payments.reconciled").exists())

    def test_only_old_open_current_merchant_orders_are_queried_and_credited_once(self):
        order = self.order(**LIVE, created_at=self.older)
        self.order(**LIVE)
        self.order(**LIVE, created_at=self.older, last_queried_at=timezone.now())
        self.order(environment="production", merchant_id="other", created_at=self.older)
        self.order(created_at=self.older)
        self.query.return_value = {
            "MerchantTradeNo": order.merchant_trade_no, "MerchantID": order.merchant_id,
            "TradeStatus": "1", "TradeAmt": str(order.amount_twd),
        }
        output = self.scheduled()
        self.scheduled()
        self.assertEqual(self.query.call_count, 1)
        self.assertEqual(self.query.call_args.args[1], order.merchant_trade_no)
        order.refresh_from_db()
        self.assertEqual(order.status, PaymentOrder.Status.PAID)
        self.assertEqual(self.credits(), order.credits)
        self.assertNotIn(order.merchant_trade_no, output)
        self.assertEqual(ActivityLog.objects.get(action="payments.reconciled").details["paid"], 1)

    def test_provider_limits_stop_immediately_and_report_a_failed_batch(self):
        self.order(**LIVE, created_at=self.older)
        self.order(**LIVE, created_at=self.older)
        self.query.side_effect = EcpayError("rate_limited", "private provider detail")
        with self.assertRaisesMessage(CommandError, "查詢失敗"):
            self.scheduled()
        self.assertIn("暫停中", self.scheduled())
        self.assertEqual(self.query.call_count, 1)
        event = ActivityLog.objects.get(action="payments.reconciled")
        self.assertFalse(event.succeeded)
        self.assertEqual(event.details["errors"], 1)
        self.assertNotIn("private", str(event.details))
        self.assertEqual(self.credits(), 0)
