"""只在部署時檢查的正式設定，以及資料留存預設值。"""
import logging
import sys
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.core import checks
from django.test import RequestFactory, SimpleTestCase, override_settings

from .error_reporting import BriefAdminEmailHandler, ProductionFormatter
from .test_deploy_guards import _settings_value


@override_settings(
    ALLOWED_HOSTS=["localhost", "127.0.0.1", "texere.example.org", "203.0.113.10"],
    CSRF_TRUSTED_ORIGINS=["https://texere.example.org"],
    TEXERE_PUBLIC_BASE_URL="https://texere.example.org",
    ECPAY_ENABLED=False,
    ECPAY_CALLBACK_BASE_URL="",
    EMAIL_HOST="",
    AI_MAX_CONCURRENT_GENERATIONS=12,
    AI_MAX_CONCURRENT_GENERATIONS_PER_USER=2,
)
class ProductionChecksTests(SimpleTestCase):
    def issues(self, deploy=True):
        issues = checks.run_checks(tags=[checks.Tags.security], include_deployment_checks=deploy)
        return {issue.id for issue in issues if issue.id.startswith("texere.")}

    def test_valid_origins_and_live_checkout(self):
        self.assertEqual(self.issues(), set())
        with self.settings(
            ECPAY_ENABLED=True, ECPAY_ENVIRONMENT="production", ECPAY_ACCEPT_SIMULATED_PAYMENTS=False,
            ECPAY_CALLBACK_BASE_URL="https://203.0.113.10:443",
        ):
            self.assertEqual(self.issues(), set())

    def test_no_wildcards_or_local_only_hosts(self):
        for host in ("localhost", "127.0.0.1", "127.0.0.2", "*", ".example.org", "site:80", "0.0.0.0"):
            with self.subTest(host=host), self.settings(ALLOWED_HOSTS=[host], TEXERE_PUBLIC_BASE_URL=""):
                self.assertEqual(self.issues(), {"texere.E001"})

    def test_strict_https_origins(self):
        for url in (
            "http://texere.example.org", "https://*.example.org", "https://texere.example.org/path",
            "https://user@texere.example.org", "https://texere.example.org:65536",
        ):
            with self.subTest(url=url), self.settings(CSRF_TRUSTED_ORIGINS=[url], TEXERE_PUBLIC_BASE_URL=url):
                self.assertEqual(self.issues(), {"texere.E002", "texere.E003"})

    @override_settings(
        ECPAY_ENABLED=True, ECPAY_ENVIRONMENT="stage", ECPAY_ACCEPT_SIMULATED_PAYMENTS=False,
        ECPAY_CALLBACK_BASE_URL="https://other.example.org", TEXERE_PUBLIC_BASE_URL="https://localhost",
    )
    def test_staging_and_foreign_callback_are_rejected_only_at_deploy(self):
        self.assertEqual(self.issues(deploy=False), set())
        self.assertEqual(self.issues(), {"texere.E003", "texere.E004", "texere.E005"})
        with self.settings(ECPAY_ENVIRONMENT="production", ECPAY_ACCEPT_SIMULATED_PAYMENTS=True):
            self.assertIn("texere.E004", self.issues())

    @override_settings(EMAIL_HOST="smtp.example.org", EMAIL_HOST_PASSWORD="test", AI_MAX_CONCURRENT_GENERATIONS=-1)
    def test_smtp_and_negative_generation_limits(self):
        for enabled in (True, False):
            with self.settings(EMAIL_USE_TLS=enabled, EMAIL_USE_SSL=enabled):
                self.assertEqual(self.issues(), {"texere.E006", "texere.E007"})

    def test_ai_content_is_opt_in_for_new_production_logs(self):
        for debug, env, expected in (("0", {}, "False"), ("1", {}, "True"), ("0", {"TEXERE_AI_LOG_CONTENT": "1"}, "True")):
            with self.subTest(debug=debug, env=env):
                code, value, error = _settings_value(
                    "settings.AI_LOG_CONTENT", DJANGO_SECRET_KEY="g" * 60, DJANGO_DEBUG=debug, **env
                )
                self.assertEqual(code, 0, error)
                self.assertEqual(value, expected)


@override_settings(DEBUG=False, ADMINS=[("Ops", "ops@example.org")])
class ProductionLogTests(SimpleTestCase):
    def test_production_error_retains_location_without_private_content(self):
        request = RequestFactory().post("/account/private-link/", {"text": "private-form"}, HTTP_COOKIE="private-cookie")
        request.resolver_match = SimpleNamespace(view_name="accounts:recover")
        request.activity_request_id = uuid4()
        try:
            raise ValueError("private-exception")
        except ValueError:
            record = logging.LogRecord(
                "django.request", logging.ERROR, __file__, 27, "Server Error %s", (request.path,), sys.exc_info()
            )
        record.request = request
        record.status_code = 500
        record.exc_text = "private-traceback"
        record.stack_info = "private-stack"
        console = ProductionFormatter().format(record)
        handler = BriefAdminEmailHandler()
        with patch.object(handler, "send_mail") as mail:
            handler.emit(record)
        mail.assert_called_once()
        for message in (console, " ".join(mail.call_args.args)):
            self.assertNotIn("private-", message)
            for expected in ("ValueError", str(request.activity_request_id), "accounts:recover", "500", "test_production.py"):
                self.assertIn(expected, message)
        self.assertEqual(record.exc_text, "private-traceback")
        self.assertIn(request.path, record.getMessage())
        with self.settings(DEBUG=True):
            self.assertIn(request.path, ProductionFormatter().format(record))

    def test_security_warning_without_request_and_app_exception(self):
        record = logging.LogRecord("django.security.csrf", logging.WARNING, __file__, 1, "private-url", (), None)
        self.assertNotIn("private-url", ProductionFormatter().format(record))
        record.name = "books"
        record.exc_info = (ValueError, ValueError("private-exception"), None)
        self.assertNotIn("private-", ProductionFormatter().format(record))
        record.exc_info = None
        record.msg = "normal activity"
        self.assertEqual(ProductionFormatter().format(record), "normal activity")
