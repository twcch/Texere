"""部署防呆：SQLite 路徑與備份、DEBUG 的推斷、不寫死第三方網域、正式環境的 bootstrap 管理員、代理標頭的信任。"""
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.conf import settings
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase, override_settings

from accounts.models import User


def _settings_value(expression, **env):
    """設定在匯入時就決定了。用乾淨的子行程測試，排除開發機 .env 的影響。"""
    code = (
        "import core.env; core.env.load_env_file = lambda path: None; "
        "import os; os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings'); "
        f"from django.conf import settings; print({expression})"
    )
    environment = {
        key: value for key, value in os.environ.items()
        if not key.startswith(("DJANGO_", "TEXERE_"))
    }
    environment.update(env)
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=settings.BASE_DIR, env=environment,
        capture_output=True, text=True,
    )
    return result.returncode, result.stdout.strip(), result.stderr


class SQLiteSettingsTests(SimpleTestCase):
    def test_local_and_production_use_the_same_sqlite_defaults(self):
        for env in ({}, {"DJANGO_SECRET_KEY": "x" * 50}):
            with self.subTest(production=bool(env)):
                code, value, stderr = _settings_value(
                    "settings.DATABASES['default']['ENGINE'], settings.DATABASES['default']['NAME'], "
                    "settings.DATABASES['default']['OPTIONS']['transaction_mode'], "
                    "settings.DATABASES['default']['OPTIONS']['timeout'], "
                    "settings.DATABASES['default'].get('CONN_MAX_AGE', 0)", **env,
                )
                expected = f"django.db.backends.sqlite3 {settings.PROJECT_ROOT / 'data/db.sqlite3'} IMMEDIATE 20 0"
                self.assertEqual((code, value), (0, expected), stderr)

    def test_custom_path_must_be_absolute(self):
        with TemporaryDirectory() as directory:
            database = Path(directory) / "custom.sqlite3"
            code, value, stderr = _settings_value("settings.DATABASES['default']['NAME']", TEXERE_SQLITE_PATH=str(database))
            self.assertEqual((code, value), (0, str(database)), stderr)
        code, _, stderr = _settings_value("settings.DATABASES", TEXERE_SQLITE_PATH="custom.sqlite3")
        self.assertNotEqual(code, 0)
        self.assertIn("TEXERE_SQLITE_PATH", stderr)

    def test_legacy_url_never_creates_or_selects_an_empty_database(self):
        with TemporaryDirectory() as directory:
            database = Path(directory) / "db.sqlite3"
            for content in (None, b"", b"not sqlite"):
                with self.subTest(content=content):
                    if content is not None:
                        database.write_bytes(content)
                    code, _, stderr = _settings_value(
                        "settings.DATABASES", TEXERE_DATABASE_URL="postgres://u:private@localhost/old",
                        TEXERE_SQLITE_PATH=str(database),
                    )
                    self.assertNotEqual(code, 0)
                    self.assertIn("TEXERE_DATABASE_URL", stderr)
                    self.assertNotIn("private@", stderr)
                    if content is None:
                        self.assertFalse(database.exists())
                    else:
                        self.assertEqual(database.read_bytes(), content)

    def test_stale_terminal_url_only_allows_populated_development_database(self):
        with TemporaryDirectory() as directory:
            database = Path(directory) / "db.sqlite3"
            env = {
                "TEXERE_DATABASE_URL": "postgres://u:private@localhost/texere",
                "TEXERE_SQLITE_PATH": str(database),
            }
            with closing(sqlite3.connect(database)) as db:
                db.executescript("""
                    CREATE TABLE django_migrations(app TEXT);
                    INSERT INTO django_migrations VALUES ('accounts'), ('books');
                    CREATE TABLE accounts_user(id INTEGER PRIMARY KEY);
                    CREATE TABLE books_book(id INTEGER PRIMARY KEY);
                """)
                self.assertNotEqual(_settings_value("settings.DATABASES", **env)[0], 0)
                db.execute("INSERT INTO accounts_user VALUES (1)")
                db.commit()
            code, value, stderr = _settings_value(
                "settings.DATABASES['default']['ENGINE'], settings.DATABASES['default']['NAME']", **env,
            )
            self.assertEqual((code, value), (0, f"django.db.backends.sqlite3 {database}"), stderr)
            self.assertIn("TEXERE_DATABASE_URL", stderr)
            self.assertNotIn("private@", stderr)
            code, _, stderr = _settings_value("settings.DATABASES", DJANGO_SECRET_KEY="x" * 50, **env)
            self.assertNotEqual(code, 0)
            self.assertIn("TEXERE_DATABASE_URL", stderr)
            self.assertNotIn("private@", stderr)


class SQLiteBackupTests(SimpleTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.env_file = self.root / "site.env"
        self.env_file.write_text("", encoding="utf-8")
        self.database = self.root / "shared/data/db.sqlite3"
        self.database.parent.mkdir(parents=True)
        self.target = self.root / "backup.sqlite3"

    def run_backup(self, *args, **env):
        return subprocess.run(
            ["bash", settings.PROJECT_ROOT / "deploy/texere-backup", *args],
            cwd=self.root, capture_output=True, text=True, timeout=10,
            env={
                "PATH": os.environ.get("PATH", os.defpath), "TEXERE_DEPLOY_CONF": os.devnull,
                "TEXERE_ROOT": str(self.root), "TEXERE_ENV_FILE": str(self.env_file),
                "TEXERE_BACKUP_PYTHON": sys.executable, **env,
            },
        )

    def preflight(self):
        return subprocess.run(
            [sys.executable, "-I", settings.PROJECT_ROOT / "deploy/texere-sqlite.py", self.root, self.env_file],
            capture_output=True, text=True, timeout=10,
        )

    def test_backup_includes_only_committed_wal_transactions(self):
        with closing(sqlite3.connect(self.database)) as source:
            source.execute("PRAGMA journal_mode=WAL")
            source.execute("CREATE TABLE entries (id INTEGER)")
            source.execute("INSERT INTO entries VALUES (1)")
            source.commit()
            source.execute("INSERT INTO entries VALUES (2)")
            result = self.run_backup("--to", self.target)
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.target.stat().st_mode & 0o777, 0o600)
        with closing(sqlite3.connect(self.target)) as copy:
            self.assertEqual(copy.execute("PRAGMA journal_mode").fetchone(), ("delete",))
            self.assertEqual(copy.execute("SELECT * FROM entries").fetchall(), [(1,)])

    def test_daily_rotation_preserves_legacy_and_manual_backups(self):
        database = self.root / "custom.sqlite3"
        self.env_file.write_text(f"TEXERE_SQLITE_PATH={database}\n", encoding="utf-8")
        with closing(sqlite3.connect(database)) as source:
            source.execute("CREATE TABLE entries (id INTEGER)")
        daily = self.root / "shared/backups/daily"
        daily.mkdir(parents=True)
        old = daily / "db-20000101T000000Z.sqlite3"
        legacy = daily / "db-20000101T000000Z.dump"
        manual = daily / "db-0000-manual.sqlite3"
        for path in (old, legacy, manual):
            path.touch()
        result = self.run_backup("--no-upload", TEXERE_KEEP_DAILY_BACKUPS="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(old.exists())
        self.assertTrue(legacy.exists())
        self.assertTrue(manual.exists())
        self.assertEqual(len(list(daily.iterdir())), 3)
        self.assertFalse(self.database.exists())

    def test_failed_backup_leaves_no_snapshot_or_empty_database(self):
        result = self.run_backup("--to", self.target)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.database.exists())
        self.assertFalse(self.target.exists())
        self.database.write_bytes(b"damaged")
        result = self.run_backup("--to", self.target)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.target.exists())
        self.assertFalse(list(self.root.glob(".sqlite-backup-*")))

    def test_snapshot_cannot_replace_existing_files_or_live_journals(self):
        with closing(sqlite3.connect(self.database)) as source:
            source.execute("CREATE TABLE entries (id INTEGER)")
        self.target.write_bytes(b"existing")
        for path in (self.target, Path(str(self.database) + "-wal")):
            result = self.run_backup("--to", path)
            self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.target.read_bytes(), b"existing")

    def test_preflight_guards_an_existing_installation_and_legacy_settings(self):
        result = self.preflight()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), str(self.database.resolve()))
        (self.root / "current").mkdir()
        self.assertNotEqual(self.preflight().returncode, 0)
        self.assertFalse(self.database.exists())
        self.database.touch()
        self.assertNotEqual(self.preflight().returncode, 0)
        self.env_file.write_text("TEXERE_DATABASE_URL=postgres://u:private@localhost/old\n", encoding="utf-8")
        result = self.run_backup("--to", self.target)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("TEXERE_DATABASE_URL", result.stderr)
        self.assertNotIn("private@", result.stderr)

    def test_preflight_rejects_public_and_automatically_pruned_paths(self):
        for directory in ("shared/data/media", "shared/data/staticfiles", "shared/backups", "releases", "venvs"):
            with self.subTest(directory=directory):
                database = self.root / directory / "private.sqlite3"
                self.env_file.write_text(f"TEXERE_SQLITE_PATH={database}\n", encoding="utf-8")
                self.assertNotEqual(self.preflight().returncode, 0)

    def test_daily_backups_cannot_rotate_the_live_database(self):
        with closing(sqlite3.connect(self.database)) as source:
            source.execute("CREATE TABLE entries (id INTEGER)")
        result = self.run_backup("--no-upload", TEXERE_BACKUP_DIR=str(self.database.parent))
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(list(self.database.parent.iterdir()), [self.database])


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
