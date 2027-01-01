"""使用合成金額、替身回應與獨立 SQLite，不連線至供應商或 SMTP。"""
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from io import StringIO
from threading import Barrier
from unittest.mock import Mock, patch

from django.contrib import admin
from django.core import mail
from django.core.cache import cache
from django.core.management import call_command
from django.db import DatabaseError, connections
from django.test import RequestFactory, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import CreditReservation, SupportPack, User
from accounts.services import purchase_support_pack
from audit.ai_log import start_call
from audit.models import ActivityLog, AiCallLog
from books import services
from books.idea_models import PromptIdeaBatch
from core.models import SiteConfiguration

from .budget import State, parse_cost, reserve, settle
from .models import DailyReport, ModelGuard, Policy, ProviderUse
from .reports import dashboard, ledger_mismatches, report

MODEL = "example/author"


def actor():
    return User.objects.create_user("finops", birth_date="1990-01-01")


def reply(cost="0.0001", *, status=200):
    response = Mock(status_code=status)
    response.json.return_value = {"choices": [{"message": {"content": "回覆"}}], "usage": {"cost": cost}}
    return response


class ProviderBudgetTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = actor()
        self.config = SiteConfiguration.get()
        self.config.openrouter_api_key = "test"
        self.config.ai_log_enabled = False
        self.config.save()
        self.policy = Policy.objects.create(
            daily_usd=Decimal("0.002"), daily_calls=3, credit_twd=Decimal("0.1"), usd_twd=32,
        )
        self.guard = ModelGuard.objects.create(model_ref=MODEL, reserve_usd=Decimal("0.002"))

    def recorder(self):
        return start_call(actor=self.user, purpose=AiCallLog.Purpose.CHAT, model_ref=MODEL)

    def complete(self, record):
        return services.complete_chat(MODEL, [], self.config, response_format={"type": "json_object"}, record=record)

    @patch("books.services._post")
    def test_disabled_audit_still_measures_and_blocks_before_send(self, post):
        post.return_value = reply()
        record = self.recorder()
        self.assertEqual(self.complete(record), "回覆")
        record.finish(charged_credits=2)
        record.finish(charged_credits=1)
        with self.assertRaisesMessage(services.LlmError, "預算不足"):
            self.complete(self.recorder())
        post.assert_called_once()
        use = ProviderUse.objects.get()
        self.assertEqual((use.cost, use.credits, use.user_id), (100000, 2, self.user.pk))
        self.assertFalse(AiCallLog.objects.exists())
        result = report(use.day)
        self.assertEqual(result["estimated_twd"], "0.2000")
        self.assertEqual(result["models"][0]["estimated_margin_twd"], "0.1968")
        self.assertEqual(result["paid_twd"], 0)

    @patch("books.services._post")
    def test_audit_failure_still_enforces_per_user_quota(self, post):
        self.policy.daily_usd, self.policy.daily_calls = None, 1
        self.policy.save()
        post.return_value = reply()
        with patch("audit.ai_log.logging_enabled", return_value=True), patch(
            "audit.ai_log.AiCallLog.objects.create", side_effect=DatabaseError()
        ):
            self.complete(self.recorder())
            with self.assertRaisesMessage(services.LlmError, "呼叫上限"):
                self.complete(self.recorder())
        post.assert_called_once()
        self.assertEqual(ProviderUse.objects.get().user_id, self.user.pk)

    @patch("books.services._post")
    def test_retry_counts_as_second_attempt_and_retains_missing_cost(self, post):
        self.policy.daily_usd = Decimal("0.004")
        self.policy.save()
        post.side_effect = [reply(status=422), reply()]
        record = self.recorder()
        self.complete(record)
        record.finish(charged_credits=8)
        self.assertEqual(list(ProviderUse.objects.order_by("pk").values_list("state", "credits")), [
            (State.RETRY, 0), (State.SUCCESS, 8),
        ])
        self.assertEqual(DailyReport.objects.get().exposure, 2100000)

    @patch("books.services._post")
    def test_streaming_usage_and_early_disconnect(self, post):
        post.return_value = reply()
        post.return_value.iter_lines.side_effect = lambda **kw: iter([
            'data: {"choices":[{"delta":{"content":"內容"}}]}',
            'data: {"usage":{"cost":0.000017}}',
            'data: [DONE]',
        ])
        self.policy.daily_usd = Decimal("0.004")
        self.policy.save()
        self.config.ai_log_enabled = True
        self.config.save()
        for early in (False, True):
            record = self.recorder()
            stream = services.stream_chat(MODEL, [], self.config, record=record)
            self.assertEqual(next(stream), "內容")
            if early:
                stream.close()
                record.disconnected(charged_credits=1)
            else:
                self.assertEqual(list(stream), [])
                record.finish(charged_credits=2)
        self.assertEqual(list(ProviderUse.objects.order_by("pk").values_list("state", "cost", "credits")), [
            (State.SUCCESS, 17000, 2), (State.DISCONNECT, None, 1),
        ])
        self.assertEqual(DailyReport.objects.get().exposure, 2017000)
        self.assertEqual(ModelGuard.objects.get().failures, 0)

    def test_unpriced_overrun_and_duplicate_settlement(self):
        with self.assertRaisesMessage(services.LlmError, "單次預算"):
            reserve("unknown", self.user.pk)
        use = reserve(MODEL, self.user.pk)
        settle(use, State.SUCCESS, 2500000)
        settle(use, State.SUCCESS, 0)
        self.assertEqual(DailyReport.objects.get().exposure, 2500000)
        self.assertTrue(ModelGuard.objects.get().overspent)
        with self.assertRaisesMessage(services.LlmError, "暫停服務"):
            reserve(MODEL, self.user.pk)

    def test_failures_pause_and_resume_after_cooldown(self):
        self.policy.failure_limit = 2
        self.policy.save()
        for _ in range(2):
            settle(reserve(MODEL, self.user.pk), State.FAILURE, 0)
        with self.assertRaisesMessage(services.LlmError, "暫停服務"):
            reserve(MODEL, self.user.pk)
        ModelGuard.objects.update(paused_until=timezone.now() - timedelta(seconds=1))
        settle(reserve(MODEL, self.user.pk), State.SUCCESS, 0)
        self.assertEqual(ModelGuard.objects.get().failures, 0)

    def test_previous_day_late_settlement_only_updates_that_budget(self):
        yesterday = timezone.now() - timedelta(days=1)
        with patch("finops.budget.timezone.now", return_value=yesterday):
            old = reserve(MODEL, self.user.pk)
        today = reserve(MODEL, self.user.pk)
        self.assertNotEqual(today.day, old.day)
        call_command("check_finops", "--scheduled", stdout=StringIO())
        self.assertEqual(DailyReport.objects.get(day=old.day).snapshot["unknown"], 1)
        settle(old, State.SUCCESS, 77)
        call_command("check_finops", "--scheduled", stdout=StringIO())
        self.assertEqual(DailyReport.objects.get(day=old.day).snapshot["unknown"], 0)
        self.assertEqual(DailyReport.objects.get(day=old.day).exposure, 77)
        self.assertEqual(DailyReport.objects.get(day=today.day).exposure, 2000000)

    def test_midday_enabling_cannot_ignore_earlier_missing_charge(self):
        self.policy.daily_usd = None
        self.policy.save()
        settle(reserve("another", self.user.pk), State.FAILURE, None)
        self.policy.daily_usd = Decimal("1.00")
        self.policy.save()
        with self.assertRaisesMessage(services.LlmError, "預算不足"):
            reserve(MODEL, self.user.pk)

    def test_cost_parser_is_conservative(self):
        self.assertEqual(parse_cost("0.0000000001"), 1)
        self.assertEqual(parse_cost(0), 0)
        for value in (True, -1, "not a number", "Infinity", "NaN", {}, []):
            self.assertIsNone(parse_cost(value))

    @patch("books.services._post")
    def test_unavailable_budget_or_settlement(self, post):
        with patch("finops.budget.reserve", side_effect=DatabaseError()), self.assertRaises(services.LlmError):
            self.complete(self.recorder())
        post.assert_not_called()
        post.return_value = reply()
        with patch("finops.budget.settle", side_effect=DatabaseError()):
            self.assertEqual(self.complete(self.recorder()), "回覆")
        self.assertEqual(DailyReport.objects.get().exposure, 2000000)
        with self.assertRaises(services.LlmError):
            self.complete(self.recorder())
        post.assert_called_once()


class ReportingTests(TestCase):
    def setUp(self):
        self.user = actor()

    def run_report(self, *args):
        output = StringIO()
        call_command("check_finops", "--json", *args, stdout=output)
        return json.loads(output.getvalue())

    def test_ledger_excludes_both_kinds_of_open_holds(self):
        self.user.add_credits(100, "入帳")
        self.assertTrue(self.user.reserve_credits(45))
        CreditReservation.objects.create(
            user=self.user, amount=40, purpose="chapter", expires_at=timezone.now() + timedelta(minutes=10),
        )
        PromptIdeaBatch.objects.create(user=self.user, resource_id=1, scope="chapter", estimated_credits=5)
        self.assertEqual(ledger_mismatches().count(), 0)
        User.objects.filter(pk=self.user.pk).update(credits=100)
        self.assertEqual(self.run_report("--ledger")["mismatch_ids"], [self.user.pk])
        self.assertFalse(DailyReport.objects.exists())
        self.run_report("--scheduled")
        self.assertEqual(DailyReport.objects.get().mismatches, 1)
        self.assertEqual(dashboard()["mismatches"], 1)
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 100)

    def test_anomalies_and_unknown_valuation(self):
        day = timezone.localdate()
        Policy.objects.create(network_warning=1, volume_warning=4, free_warning=1)
        for i in range(5):
            for age, cost in ((1, 50), (0, 101)):
                ProviderUse.objects.create(
                    user=self.user, day=day - timedelta(days=age), cost=cost,
                    model_ref=MODEL, reserved=500, state=State.SUCCESS, credits=0,
                )
        pack = SupportPack.objects.create(name="禮包", credits=1, price_twd=0)
        purchase_support_pack(user=self.user, support_pack=pack)
        ActivityLog.objects.create(
            actor=self.user, action="billing.support_pack_purchased", details={"payment_mode": "free"},
            ip_address="192.0.2.0",
        )
        result = self.run_report()
        self.assertIsNone(result["estimated_margin_twd"])
        self.assertTrue({"free", "network", "volume", "spike"} <= result["alerts"].keys())

    @override_settings(
        EMAIL_HOST="mail.example", ADMINS=[("營運", "ops@example.org")], OPENROUTER_BALANCE_KEY="test-purpose",
        EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    )
    @patch("finops.management.commands.check_finops.requests.get")
    def test_balance_and_notification_deduplication(self, get):
        Policy.objects.create(low_balance_usd=Decimal("1.0"))
        self.run_report()
        get.assert_not_called()
        get.return_value.status_code = 200
        get.return_value.json.return_value = {"data": {"total_credits": 50, "total_usage": 49.8}}
        for _ in range(2):
            result = self.run_report("--scheduled", "--notify")
            self.assertEqual(result["balance_usd"], "0.2")
            self.assertIn("low_balance", result["alerts"])
        self.assertEqual(len(mail.outbox), 1)
        self.assertNotIn("test-purpose", mail.outbox[0].body)
        self.assertEqual(get.call_args.args[0], "https://openrouter.ai/api/v1/credits")
        self.assertIs(get.call_args.kwargs["allow_redirects"], False)
        get.return_value.status_code = 307
        self.assertIn("balance_error", self.run_report("--scheduled")["alerts"])

    def test_admin_permissions_and_display(self):
        request = RequestFactory().get("/")
        request.user = self.user
        self.user.is_staff = True
        for model in (ModelGuard, DailyReport, ProviderUse, Policy):
            self.assertFalse(admin.site._registry[model].has_view_permission(request))
        self.user.is_superuser = True
        self.user.save()
        self.client.force_login(self.user)
        settle(reserve("<tag>", self.user.pk), State.SUCCESS, 15)
        self.run_report("--scheduled")
        url = reverse("admin:finops_dailyreport_change", args=[timezone.localdate()])
        response = self.client.get(url)
        self.assertContains(response, "&lt;tag&gt;")
        self.assertNotContains(response, "<tag>")


class ParallelReservationTests(TransactionTestCase):
    def test_only_one_request_can_spend_last_budget(self):
        Policy.objects.create(daily_usd=Decimal("0.01"))
        ModelGuard.objects.create(model_ref=MODEL, reserve_usd=Decimal("0.01"))
        user_id = actor().pk
        start = Barrier(2, timeout=10)

        def launch(_):
            try:
                start.wait()
                try:
                    reserve(MODEL, user_id)
                except services.LlmError:
                    return False
                return True
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sum(pool.map(launch, range(2))), 1)
        self.assertEqual(ProviderUse.objects.count(), 1)
        self.assertEqual(DailyReport.objects.get().exposure, 10000000)
