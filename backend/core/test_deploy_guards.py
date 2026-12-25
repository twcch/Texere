"""部署防呆：資料庫網址必填、DEBUG 的推斷、不寫死第三方網域、正式環境的 bootstrap 管理員、代理標頭的信任。"""
import os
import subprocess
import sys
from io import StringIO
from unittest.mock import patch

from django.conf import settings
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase, override_settings

from accounts.models import User


def _settings_value(expression, **env):
    """在乾淨的子行程載入 settings 並印出表達式；settings 在匯入時就決定了，只能這樣測。

    資料庫網址必填，先給一個不會連線的值；要測漏設的情況就傳空字串蓋掉，.env 也補不回來。
    """
    code = (
        "import os; os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings'); "
        f"from django.conf import settings; print({expression})"
    )
    environment = {
        key: value for key, value in os.environ.items()
        if not key.startswith(("DJANGO_", "TEXERE_"))
    }
    environment.update({"TEXERE_DATABASE_URL": "postgres://u:p@127.0.0.1:5432/unused", **env})
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=settings.BASE_DIR, env=environment,
        capture_output=True, text=True,
    )
    return result.returncode, result.stdout.strip(), result.stderr


class DatabaseUrlGuardTests(SimpleTestCase):
    def test_settings_refuse_to_start_without_a_database_url(self):
        code, _, stderr = _settings_value("settings.DATABASES", TEXERE_DATABASE_URL="")
        self.assertNotEqual(code, 0)
        self.assertIn("必須設定 TEXERE_DATABASE_URL", stderr)

    def test_settings_use_the_database_url(self):
        code, value, stderr = _settings_value("settings.DATABASES['default']['ENGINE'], settings.DATABASES['default']['NAME']")
        self.assertEqual((code, value), (0, "django.db.backends.postgresql unused"), stderr)


class DatabaseConnectionReuseTests(SimpleTestCase):
    EXPRESSION = "settings.DATABASES['default']['CONN_MAX_AGE'], settings.DATABASES['default']['CONN_HEALTH_CHECKS']"

    def test_production_keeps_connections_and_checks_them_before_reuse(self):
        code, value, stderr = _settings_value(self.EXPRESSION, DJANGO_SECRET_KEY="x" * 50)
        self.assertEqual((code, value), (0, "60 True"), stderr)

    def test_development_closes_them_so_the_database_can_be_rebuilt(self):
        code, value, stderr = _settings_value(self.EXPRESSION)
        self.assertEqual((code, value), (0, "0 True"), stderr)


class DebugInferenceTests(SimpleTestCase):
    def test_no_environment_at_all_means_local_development(self):
        self.assertEqual(_settings_value("settings.DEBUG")[1], "True")

    def test_production_variables_without_the_flag_turn_debug_off(self):
        secret = "x" * 50
        for env in (
            {"DJANGO_SECRET_KEY": secret},
            {"DJANGO_SECRET_KEY": secret, "DJANGO_ALLOWED_HOSTS": "texere.example.com"},
            {"DJANGO_SECRET_KEY": secret, "DJANGO_CSRF_TRUSTED_ORIGINS": "https://texere.example.com"},
        ):
            with self.subTest(env=sorted(env)):
                code, value, _ = _settings_value("(settings.DEBUG, settings.ECPAY_ENABLED)", **env)
                self.assertEqual((code, value), (0, "(False, False)"))

    def test_hosts_without_a_secret_key_refuse_to_start_instead_of_falling_back_to_debug(self):
        code, _, stderr = _settings_value("settings.DEBUG", DJANGO_ALLOWED_HOSTS="texere.example.com")
        self.assertNotEqual(code, 0)
        self.assertIn("DJANGO_SECRET_KEY", stderr)

    def test_an_explicit_flag_always_wins(self):
        code, value, _ = _settings_value("settings.DEBUG", DJANGO_DEBUG="1", DJANGO_SECRET_KEY="x" * 50)
        self.assertEqual((code, value), (0, "True"))

    def test_no_third_party_host_is_hardcoded(self):
        _, hosts, _ = _settings_value("settings.ALLOWED_HOSTS + settings.CSRF_TRUSTED_ORIGINS")
        self.assertNotIn("ngrok", hosts)
        self.assertNotIn("https://", hosts)
        _, hosts, _ = _settings_value(
            "settings.ALLOWED_HOSTS + settings.CSRF_TRUSTED_ORIGINS",
            DJANGO_SECRET_KEY="x" * 50, DJANGO_ALLOWED_HOSTS=" a.example , b.example",
            DJANGO_CSRF_TRUSTED_ORIGINS="https://a.example",
        )
        self.assertIn("'a.example'", hosts)
        self.assertIn("'b.example'", hosts)
        self.assertIn("'https://a.example'", hosts)


class BootstrapAdminGuardTests(TestCase):
    def bootstrap(self, password="", birth_date="1990-01-01"):
        with patch.dict(os.environ, {"TEXERE_BOOTSTRAP_ADMIN_PASSWORD": password}):
            output = StringIO()
            call_command("bootstrap", "--no-demo", admin_birth_date=birth_date, stdout=output)
        return output.getvalue()

    @override_settings(DEBUG=False)
    def test_production_bootstrap_does_not_create_the_default_password_admin(self):
        output = self.bootstrap()
        self.assertFalse(User.objects.filter(is_superuser=True).exists())
        self.assertIn("createsuperuser", output)

    @override_settings(DEBUG=False)
    def test_production_bootstrap_uses_the_provided_password(self):
        output = self.bootstrap(password="a-long-operator-password")
        admin = User.objects.get(username="admin")
        self.assertTrue(admin.is_superuser)
        self.assertTrue(admin.check_password("a-long-operator-password"))
        self.assertNotIn("a-long-operator-password", output)

    @override_settings(DEBUG=True)
    def test_development_bootstrap_keeps_the_documented_default(self):
        self.bootstrap()
        self.assertTrue(User.objects.get(username="admin").check_password("texere-admin"))

    def test_bootstrap_requires_a_valid_birth_date_for_a_new_admin(self):
        for birthday in (None, "invalid", "9999-01-01"):
            with self.subTest(birthday=birthday):
                self.bootstrap(birth_date=birthday)
                self.assertFalse(User.objects.filter(is_superuser=True).exists())


class ProxyHeaderTrustTests(TestCase):
    CLIENT_ID = "00000000-0000-4000-8000-000000000001"

    def test_client_supplied_request_id_is_ignored_by_default(self):
        response = self.client.get("/", HTTP_X_REQUEST_ID=self.CLIENT_ID)
        self.assertNotEqual(response["X-Request-ID"], self.CLIENT_ID)

    @override_settings(TRUST_PROXY_HEADERS=True)
    def test_request_id_from_a_trusted_proxy_is_kept(self):
        response = self.client.get("/", HTTP_X_REQUEST_ID=self.CLIENT_ID)
        self.assertEqual(response["X-Request-ID"], self.CLIENT_ID)
