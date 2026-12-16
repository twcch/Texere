"""/healthz 供部署與外部監控：回報資料庫與快取狀態，不留活動紀錄，維護模式下仍可用。"""
from unittest.mock import patch

from django.conf import settings
from django.core.cache import cache
from django.test import TestCase

from audit.models import ActivityLog

from .env import parse_admins
from .models import SiteConfiguration


class HealthCheckTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_healthz_reports_ok_without_logging_activity(self):
        before = ActivityLog.objects.count()
        response = self.client.get("/healthz")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok", "checks": {"database": "ok", "cache": "ok"}})
        self.assertEqual(response["Cache-Control"], "no-store")
        self.assertEqual(ActivityLog.objects.count(), before)

    def test_healthz_stays_available_during_maintenance(self):
        config = SiteConfiguration.get()
        config.maintenance_mode = True
        config.save()
        self.assertEqual(self.client.get("/healthz").status_code, 200)
        self.assertEqual(self.client.get("/books/").status_code, 503)

    def test_failed_check_returns_503_without_internal_details(self):
        with patch("core.views.run_health_checks", return_value={"database": "error: OperationalError", "cache": "ok"}):
            response = self.client.get("/healthz")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["status"], "error")
        self.assertEqual(response.json()["checks"]["database"], "error: OperationalError")

    def test_only_get_is_allowed(self):
        self.assertEqual(self.client.post("/healthz").status_code, 405)


class OperationsSettingsTests(TestCase):
    def test_parse_admins_accepts_named_and_bare_addresses(self):
        self.assertEqual(
            parse_admins("Ops <ops@example.com>, admin@example.com ,, bad-address"),
            [("Ops", "ops@example.com"), ("admin@example.com", "admin@example.com")],
        )
        self.assertEqual(parse_admins(""), [])

    def test_logging_sends_application_logs_to_the_console_and_errors_to_admins(self):
        logging_config = settings.LOGGING
        self.assertIn("console", logging_config["handlers"])
        self.assertIn("console", logging_config["root"]["handlers"])
        self.assertIn("mail_admins", logging_config["loggers"]["django"]["handlers"])
        self.assertFalse(logging_config["loggers"]["django"]["propagate"])
        # 404 之類的 4xx 只留在 nginx 存取日誌；應用程式日誌只記 500。
        self.assertEqual(logging_config["loggers"]["django.request"]["level"], "ERROR")
