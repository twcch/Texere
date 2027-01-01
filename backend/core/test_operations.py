"""營運數據的口徑、資料範圍、告警與 SQLite 量測。"""
import json
from datetime import timedelta
from io import StringIO
from smtplib import SMTPException
from unittest.mock import Mock, patch

from django.contrib import admin
from django.contrib.auth.models import Permission
from django.core import mail
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import OperationalError, connection, transaction
from django.http import HttpResponse
from django.test import (
    RequestFactory,
    SimpleTestCase,
    TestCase,
    TransactionTestCase,
    override_settings,
)
from django.urls import reverse
from django.utils import timezone

from accounts.models import SupportPack, User
from audit.middleware import ActivityLogMiddleware
from audit.models import ActivityLog, AiCallLog
from payments.models import PaymentOrder

from .admin_dashboard import admin_operations
from .db_errors import SQLiteWaits
from .testing import lock_conflict


def report(*args):
    output = StringIO()
    call_command("check_operations", "--json", *args, stdout=output, stderr=StringIO())
    return json.loads(output.getvalue())


class OperationsTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("sample-ops", birth_date="1990-01-01")

    def payment(self, number, *, status="needs_review", **kwargs):
        pack = SupportPack.objects.create(name=f"禮包{number}", credits=100, price_twd=100)
        return PaymentOrder.objects.create(
            merchant_trade_no=f"PRIVATE{number}", user=self.user, support_pack=pack,
            amount_twd=100, status=status, merchant_id="ops", environment="production", **kwargs,
        )

    def test_admin_reports_only_permitted_sections_and_respects_scope(self):
        self.user.is_staff = True
        self.user.save(update_fields=["is_staff"])
        self.user.user_permissions.add(
            Permission.objects.get(codename="view_paymentorder"), Permission.objects.get(codename="view_aicalllog"),
        )
        self.payment(1)
        self.client.force_login(self.user)
        response = self.client.get(reverse("admin:index"))
        self.assertContains(response, "正式金流")
        self.assertNotContains(response, "平均耗時")
        self.assertNotContains(response, "活躍會員")
        self.assertNotContains(response, "點數餘額為負")
        request = RequestFactory().get("/admin/")
        request.user = self.user
        self.user.get_all_permissions()
        with patch.object(admin.site._registry[PaymentOrder], "get_queryset", return_value=PaymentOrder.objects.none()):
            with self.assertNumQueries(0):
                sections = admin_operations(admin.site, request)["sections"]
        self.assertEqual(len(sections), 1)
        self.assertTrue(all(item["value"] == 0 for item in sections[0]["metrics"]))
        self.user.is_staff = False
        with self.assertNumQueries(0):
            self.assertIsNone(admin_operations(admin.site, request))

    def test_ai_rates_exclude_incomplete_calls_and_use_no_payloads(self):
        now = timezone.now()
        for _ in range(9):
            AiCallLog.objects.create(status="succeeded", duration_ms=1000, charged_credits=2)
        AiCallLog.objects.create(status="failed", duration_ms=3000, error_message="private details")
        AiCallLog.objects.create(
            status="disconnected", estimated_credits=1, charged_credits=2, duration_ms=40_000,
            request_messages=[{"content": "private prompt"}], response_text="private result",
        )
        pending = AiCallLog.objects.create(status="pending")
        AiCallLog.objects.filter(pk=pending.pk).update(created_at=now - timedelta(minutes=40))
        old = AiCallLog.objects.create(status="failed")
        AiCallLog.objects.filter(pk=old.pk).update(created_at=now - timedelta(hours=3))
        data = report("--hours", "1")
        values = data["metrics"]
        self.assertEqual((values["ai_calls"], values["ai_failures"], values["ai_disconnected"]), (12, 1, 1))
        self.assertEqual((values["ai_failure_rate"], values["ai_duration_ms"], values["ai_charged"]), (10, 1200, 20))
        self.assertCountEqual(data["alerts"], ["ai_failure_rate", "ai_over_estimate", "ai_stalled"])
        self.assertNotIn("private", json.dumps(data))
        self.assertEqual(report()["metrics"]["ai_failures"], 2)
        with self.assertRaises(CommandError):
            report("--hours", "0")
        with self.assertRaises(CommandError):
            report("--fail-on-alert")

    def test_usage_and_waits_count_distinct_members_and_only_recorded_diagnostics(self):
        for action in ("book.read", "book.chapter_read", "chapter.updated"):
            ActivityLog.objects.create(category="book", actor=self.user, action=action)
        ActivityLog.objects.create(category="system", action="task", source="system", actor=self.user)
        ActivityLog.objects.create(category="http", action="error", succeeded=False, status_code=500,
                                   details={"sqlite_slow": 5, "sqlite_wait_ms": 204, "sqlite_conflicts": 1})
        ActivityLog.objects.create(category="http", action="error", details={"sqlite_wait_ms": 187})
        User.objects.filter(pk=self.user.pk).update(credits=-4)
        data = report()
        values = data["metrics"]
        self.assertEqual([values[key] for key in ("active_members", "active_writers", "read_events")], [1, 1, 2])
        self.assertEqual(values["sqlite_max_ms"], 204)
        self.assertEqual(values["negative_balances"], 1)
        self.assertCountEqual(data["alerts"], ["negative_balances", "sqlite_slow", "sqlite_conflicts", "http_5xx"])

    @override_settings(ECPAY_ENABLED=True, ECPAY_ENVIRONMENT="production", ECPAY_MERCHANT_ID="ops")
    def test_payment_monitor_separates_older_review_from_recent_unqueried_orders(self):
        now = timezone.now()
        self.payment(1, created_at=now - timedelta(days=60))
        self.payment(2, status="pending", created_at=now - timedelta(hours=1))
        queried = self.payment(3, status="failed", created_at=now - timedelta(hours=1), last_queried_at=now)
        self.payment(4, status="pending", created_at=now - timedelta(hours=75))
        self.payment(5, status="pending")
        stage = self.payment(6)
        PaymentOrder.objects.filter(pk=stage.pk).update(environment="stage")
        self.assertEqual(queried.status, "failed")
        metrics = report()["metrics"]
        self.assertEqual((metrics["payment_review"], metrics["payment_overdue"]), (1, 1))
        with override_settings(ECPAY_ENABLED=False):
            self.assertEqual(report()["metrics"]["payment_overdue"], 0)

    @override_settings(ADMINS=[("Ops", "ops@example.test")], EMAIL_HOST="invalid.example.test",
                       EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_notifications_are_opt_in_aggregate_only_and_suppressed_for_six_hours(self):
        self.payment(1)
        report()
        self.assertEqual(mail.outbox, [])
        with patch("core.management.commands.check_operations.send_mail", side_effect=SMTPException("hidden")):
            with self.assertRaisesMessage(CommandError, "SMTP"):
                report("--notify")
        report("--notify")
        report("--notify")
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("已付款待人工處理", mail.outbox[0].body)
        self.assertNotIn("PRIVATE", mail.outbox[0].body)
        self.assertNotIn(self.user.username, mail.outbox[0].body)
        self.payment(2)
        report("--notify")
        self.assertEqual(len(mail.outbox), 2)
        ActivityLog.objects.filter(action="operations.alert_sent").update(created_at=timezone.now() - timedelta(hours=7))
        report("--notify")
        self.assertEqual(len(mail.outbox), 3)


class SQLiteWaitTests(SimpleTestCase):
    def test_only_lock_errors_count_and_are_still_raised(self):
        waits = SQLiteWaits()
        for problem in (OperationalError("not a lock"), lock_conflict()):
            with self.assertRaises(OperationalError):
                waits(Mock(side_effect=problem), "SELECT secret", ["private"], False, {})
        self.assertEqual(waits.details(), {"sqlite_slow": 0, "sqlite_wait_ms": 0, "sqlite_conflicts": 1})


class SQLiteWaitCaptureTests(TransactionTestCase):
    def test_middleware_measures_begin_only_and_stops_observing_after_response(self):
        def view(request):
            with transaction.atomic():
                return HttpResponse("done")

        middleware = ActivityLogMiddleware(view)
        request = RequestFactory().post("/transaction/")
        with patch("core.db_errors.perf_counter", side_effect=[3, 3.125]):
            middleware(request)
        self.assertFalse(any(isinstance(wrapper, SQLiteWaits) for wrapper in connection.execute_wrappers))
        details = ActivityLog.objects.get(path="/transaction/").details
        self.assertEqual((details["sqlite_slow"], details["sqlite_wait_ms"]), (1, 125))
