"""部署防呆：SQLite 路徑與備份、DEBUG 的推斷、不寫死第三方網域、正式環境的 bootstrap 管理員、代理標頭的信任。"""
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import zipfile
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


class NginxSiteTests(SimpleTestCase):
    def test_example_environment_renders_a_complete_site(self):
        deploy = settings.PROJECT_ROOT / "deploy"
        result = subprocess.run(
            [sys.executable, "-I", deploy / "render-nginx.py", deploy / "texere.env.example", "nginx/1.24.0"],
            capture_output=True, text=True, timeout=10, check=True,
        )
        self.assertNotIn("# TEXERE_ALLOWED_HOSTS", result.stdout)
        self.assertRegex(result.stdout, r"(?m)^    host:[^\s]+ 1;$")

    def render(self, hosts, version="1.26.0"):
        with TemporaryDirectory() as folder:
            config = Path(folder) / "site.env"
            config.write_text(f"DJANGO_SECRET_KEY=fixture-secret\nDJANGO_ALLOWED_HOSTS={hosts}\n")
            result = subprocess.run(
                [sys.executable, "-I", settings.PROJECT_ROOT / "deploy/render-nginx.py", config,
                 f"nginx version: nginx/{version} (Ubuntu)"],
                capture_output=True, text=True, timeout=10,
            )
        self.assertNotIn("fixture-secret", result.stdout + result.stderr)
        return result

    def test_hosts_are_explicit_and_http2_matches_installed_nginx(self):
        for version, legacy in (("1.24.0", True), ("1.25.1", False)):
            with self.subTest(version=version):
                result = self.render("203.0.113.10,Stories.example,stories.example,127.0.0.1", version)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.count("    host:stories.example 1;"), 1)
                self.assertIn("    host:203.0.113.10 1;", result.stdout)
                self.assertNotIn("    host:127.0.0.1 1;", result.stdout)
                self.assertEqual(result.stdout.count("if ($texere_allowed_host = 0)"), 2)
                self.assertEqual("    http2 on;" in result.stdout, not legacy)
                self.assertEqual(result.stdout.count("443 ssl http2 default_server;"), 2 if legacy else 0)

    def test_malformed_or_ambiguous_public_hosts_do_not_produce_a_site(self):
        for hosts in ("", "*", ".example.org", "localhost", "0.0.0.0", "127.0.0.2", "999.1.2.3", "host.example:443",
                      "example.org;", "a.example\nDJANGO_ALLOWED_HOSTS=b.example"):
            with self.subTest(hosts=hosts):
                result = self.render(hosts)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(result.stdout)

    def test_only_declared_webp_media_and_versioned_static_files_have_durable_caching(self):
        site = self.render("stories.example").stdout
        media = re.search(r'location ~ "([^"]+/media/[^"]+)"', site).group(1)
        for path in ("avatars/2026/12/abc.webp", "covers/7/封面.webp", "covers/17/17.webp"):
            self.assertRegex(f"/media/{path}", media)
        for path in ("covers/7/draft.txt", "other/file.webp", "avatars/backup.webp", "covers/2/.hidden.webp"):
            self.assertNotRegex(f"/media/{path}", media)
        self.assertIn("location /media/ { return 404; }", site)
        self.assertEqual(site.count("disable_symlinks on"), 2)
        self.assertIn('default "no-cache";', site)
        self.assertIn('"~^[0-9a-f]{12}$"', site)

    def test_access_log_is_minimal_and_streaming_proxy_keeps_timeout_and_scheme(self):
        site = self.render("stories.example").stdout
        log_format = site.split("log_format texere_access ", 1)[1].split(";", 1)[0]
        self.assertIn("$request_id", log_format)
        self.assertIn("$upstream_response_time", log_format)
        self.assertNotRegex(log_format, r"\$(?:request\b|request_uri|uri|http_\w+|args)")
        self.assertEqual(site.count("access_log /var/log/nginx/access.log texere_access;"), 2)
        self.assertIn("gzip off;", site)
        self.assertNotIn("gzip on;", site.split("proxy_pass ", 1)[1])
        self.assertIn("proxy_set_header X-Forwarded-Proto $scheme;", site)
        self.assertIn("proxy_set_header X-Forwarded-For $remote_addr;", site)
        self.assertIn("proxy_read_timeout 600s;", site)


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
        self.archive = self.root / "backup.zip"
        self.media = self.database.parent / "media"
        self.restored = self.root / "restored"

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

    def create_site(self):
        with closing(sqlite3.connect(self.database)) as source:
            source.executescript("""
                CREATE TABLE accounts_user (avatar TEXT);
                INSERT INTO accounts_user VALUES ('avatars/2026/12/user.webp'), (''), (NULL);
                CREATE TABLE books_book (cover_image TEXT);
                INSERT INTO books_book VALUES ('covers/7/封面.webp');
            """)
        for name in ("avatars/2026/12/user.webp", "covers/7/封面.webp"):
            path = self.media / name
            path.parent.mkdir(parents=True)
            path.write_bytes(name.encode())

    def new_identity(self, name="key"):
        if not shutil.which("age") or not shutil.which("age-keygen"):
            self.skipTest("age、age-keygen 為備份加密整合測試的必要工具。")
        key = self.root / name
        subprocess.run(["age-keygen", "-o", key], check=True, capture_output=True)
        return str(key)

    def test_encrypted_archives_support_restore_verify_drill_and_legacy_snapshots(self):
        self.create_site()
        with closing(sqlite3.connect(self.database)) as db:
            db.executescript("CREATE TABLE books_chapter (id INTEGER); CREATE TABLE payments_paymentorder (id INTEGER);")
        env = {"TEXERE_BACKUP_IDENTITY": self.new_identity()}
        self.assertEqual(self.run_backup("--archive", self.archive).returncode, 0)
        self.assertEqual(self.run_backup("--verify", self.archive, **env).returncode, 0)
        result = self.run_backup("--no-upload", **env)
        self.assertEqual(result.returncode, 0, result.stderr)
        archive, = (self.root / "shared/backups/daily").iterdir()
        self.assertTrue(archive.name.endswith(".zip.age"))
        self.assertFalse(zipfile.is_zipfile(archive))
        self.assertEqual(stat.S_IMODE(archive.stat().st_mode), 0o600)
        for command in (("--drill",), ("--verify", archive), ("--restore", archive, self.restored)):
            result = self.run_backup(*command, **env)
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.restored / "media/covers/7/封面.webp").is_file())
        result = self.run_backup("--to", self.target, **env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.target.exists())
        encrypted = self.target.with_suffix(".sqlite3.age")
        self.assertEqual(self.run_backup("--verify", encrypted, **env).returncode, 0)
        wrong = self.run_backup("--restore", encrypted, self.root / "invalid", TEXERE_BACKUP_IDENTITY=self.new_identity("another"))
        self.assertNotEqual(wrong.returncode, 0)
        self.assertFalse((self.root / "invalid").exists())
        encrypted.write_bytes(encrypted.read_bytes()[:-1])
        self.assertNotEqual(self.run_backup("--verify", encrypted, **env).returncode, 0)

    def test_fail_closed_on_cloud_without_encryption_or_missing_or_readable_key(self):
        self.create_site()
        self.assertNotEqual(self.run_backup(TEXERE_BACKUP_BUCKET="test").returncode, 0)
        key = self.root / "missing"
        env = {"TEXERE_BACKUP_IDENTITY": str(key)}
        self.assertNotEqual(self.run_backup("--archive", self.archive, **env).returncode, 0)
        key.write_text("demo")
        key.chmod(0o644)
        self.assertIn("0600", self.run_backup("--archive", self.archive, **env).stderr)
        self.assertFalse(self.archive.exists())
        self.assertFalse(self.archive.with_suffix(".zip.age").exists())
        self.assertFalse(list(self.root.glob(".sqlite-backup-*")))
        self.assertEqual(self.run_backup("--scheduled-cloud").returncode, 0)
        self.assertNotEqual(self.run_backup("--drill-cloud").returncode, 0)

    def test_offsite_upload_supplies_bearer_header_via_stdin_only(self):
        self.create_site()
        curl = self.root / "curl"
        curl.write_text("""#!/bin/bash
set -eu
if [[ "$*" == *metadata.google.internal* ]]; then
  echo '{"access_token":"fixture-token"}'
  exit
fi
[[ "$*" == *storage.googleapis.com* && "$*" == *'-H @-'* && "$*" != *fixture-token* && "$*" == *'.zip.age'* ]]
read -r header
[[ "$header" == 'Authorization: Bearer fixture-token' ]]
echo 200
""")
        curl.chmod(0o700)
        result = self.run_backup(
            TEXERE_BACKUP_BUCKET="test", PATH=f"{self.root}:{os.environ['PATH']}",
            TEXERE_BACKUP_IDENTITY=self.new_identity(),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("異地備份完成", result.stdout)
        self.assertNotIn("fixture-token", result.stdout + result.stderr)

    def test_daily_archive_contains_verified_database_and_media_in_private_files(self):
        self.create_site()
        result = self.run_backup("--no-upload")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("警告", result.stderr)
        archive, = (self.root / "shared/backups/daily").iterdir()
        self.assertRegex(archive.name, r"^db-\d{8}T\d{6}Z\.zip$")
        self.assertEqual(stat.S_IMODE(archive.stat().st_mode), 0o600)
        with zipfile.ZipFile(archive) as bundle:
            manifest = json.loads(bundle.read("manifest.json"))
            self.assertEqual(set(manifest["files"]), {
                "db.sqlite3", "media/avatars/2026/12/user.webp", "media/covers/7/封面.webp",
            })
            for name, metadata in manifest["files"].items():
                content = bundle.read(name)
                self.assertEqual(metadata["sha256"], hashlib.sha256(content).hexdigest())
                self.assertEqual(metadata["bytes"], len(content))

        # 災難還原時原站設定與原始資料可能已不可用。
        self.env_file.unlink()
        self.database.unlink()
        (self.media / "covers/7/封面.webp").unlink()
        result = self.run_backup("--verify", archive)
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.run_backup("--restore", archive, self.restored)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(stat.S_IMODE(self.restored.stat().st_mode), 0o700)
        database = self.restored / "db.sqlite3"
        self.assertEqual(stat.S_IMODE(database.stat().st_mode), 0o600)
        with closing(sqlite3.connect(database)) as db:
            cover, = db.execute("SELECT cover_image FROM books_book").fetchone()
            avatar, = db.execute("SELECT avatar FROM accounts_user LIMIT 1").fetchone()
        for name in (cover, avatar):
            path = self.restored / "media" / name
            self.assertEqual(path.read_bytes(), name.encode())
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertFalse(self.database.exists())

    def test_local_command_allows_no_media_and_warns_for_missing_uploads(self):
        self.create_site()
        self.media.rename(self.root / "offline-media")
        helper = [sys.executable, "-I", settings.PROJECT_ROOT / "deploy/texere-sqlite.py"]
        result = subprocess.run(
            [*helper, "create", self.database, self.media, self.archive],
            text=True, capture_output=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("頭像有 1 筆", result.stderr)
        self.assertIn("封面有 1 筆", result.stderr)
        self.assertFalse(self.media.exists())
        result = self.run_backup("--restore", self.archive, self.restored)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("封面有 1 筆", result.stderr)
        self.assertEqual(list((self.restored / "media").iterdir()), [])

    def test_daily_drill_reads_latest_full_archive_in_isolation_and_rejects_stale_or_missing_media(self):
        self.create_site()
        with closing(sqlite3.connect(self.database)) as db:
            db.executescript("CREATE TABLE payments_paymentorder(id INTEGER); CREATE TABLE books_chapter(id INTEGER);")
        self.assertNotEqual(self.run_backup("--drill").returncode, 0)
        self.assertEqual(self.run_backup("--no-upload").returncode, 0)
        daily, = (self.root / "shared/backups/daily").glob("db-*.zip")
        (self.media / "covers/7/封面.webp").unlink()
        self.assertEqual(self.run_backup("--archive", self.archive).returncode, 0)
        self.database.unlink()
        self.env_file.unlink()
        result = self.run_backup("--drill")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("accounts_user 回讀 3 筆", result.stdout)
        self.assertIn("還原演練通過", result.stdout)
        os.utime(daily, (1, 1))
        self.assertIn("48 小時", self.run_backup("--drill").stderr)
        self.assertIn("缺少對應媒體", self.run_backup("--drill", self.archive).stderr)
        self.assertFalse(self.database.exists())

    def test_legacy_database_only_backup_restores_without_media_or_overwriting(self):
        self.create_site()
        result = self.run_backup("--to", self.target)
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.run_backup("--verify", self.target)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("不含媒體", result.stdout)
        result = self.run_backup("--restore", self.target, self.restored)
        self.assertEqual(result.returncode, 0, result.stderr)
        recovered = self.restored / "db.sqlite3"
        self.assertEqual(recovered.read_bytes(), self.target.read_bytes())
        self.assertFalse((self.restored / "media").exists())
        recovered.write_bytes(b"do not replace")
        self.assertNotEqual(self.run_backup("--restore", self.target, self.restored).returncode, 0)
        self.assertEqual(recovered.read_bytes(), b"do not replace")

    def test_reject_media_links_and_keep_previous_daily_backup_on_failure(self):
        self.create_site()
        daily = self.root / "shared/backups/daily"
        daily.mkdir(parents=True)
        previous = daily / "db-20000101T000000Z.zip"
        previous.write_bytes(b"before")
        link = self.media / "unsafe"
        for target in (self.env_file, self.root, self.root / "missing"):
            with self.subTest(target=target):
                link.symlink_to(target)
                result = self.run_backup("--no-upload", TEXERE_KEEP_DAILY_BACKUPS="1")
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(list(daily.iterdir()), [previous])
                link.unlink()
        link.hardlink_to(self.env_file)
        self.assertNotEqual(self.run_backup("--archive", self.archive).returncode, 0)
        self.assertFalse(self.archive.exists())

    def test_refuse_public_paths_and_existing_archives(self):
        self.create_site()
        for path in (self.media / "backup.zip", self.database.parent / "staticfiles/backup.zip"):
            path.parent.mkdir(exist_ok=True)
            self.assertNotEqual(self.run_backup("--archive", path).returncode, 0)
            self.assertFalse(path.exists())
        result = self.run_backup("--archive", self.archive)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotEqual(self.run_backup("--archive", self.archive).returncode, 0)
        self.assertNotEqual(self.run_backup("--restore", self.archive, self.media / "unsafe").returncode, 0)

    def test_unsafe_or_damaged_zip_is_never_restored(self):
        self.create_site()
        result = self.run_backup("--archive", self.archive)
        self.assertEqual(result.returncode, 0, result.stderr)
        with zipfile.ZipFile(self.archive) as source:
            contents = {name: source.read(name) for name in source.namelist()}
        link = zipfile.ZipInfo("media/shortcut")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        for bad in ("media/../../../escaped", "/absolute", "media/..\\escaped", link, "media/covers/7/封面.webp"):
            with self.subTest(name=bad):
                invalid = self.root / "invalid.zip"
                with zipfile.ZipFile(invalid, "w") as output:
                    for name, data in {**contents, bad: b"tampered"}.items():
                        output.writestr(name, data)
                result = self.run_backup("--restore", invalid, self.restored)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("SHA-256" if bad == "media/covers/7/封面.webp" else "不安全", result.stderr)
                self.assertFalse(self.restored.exists())
                self.assertFalse((self.root / "escaped").exists())
                self.assertFalse(list(self.root.glob(".texere-restore-*")))
        invalid.write_bytes(self.archive.read_bytes()[:-20])
        self.assertNotEqual(self.run_backup("--verify", invalid).returncode, 0)

    def test_matching_manifest_cannot_hide_an_invalid_sqlite_snapshot(self):
        data = b"not a database"
        metadata = {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        with zipfile.ZipFile(self.archive, "w") as output:
            output.writestr("db.sqlite3", data)
            output.writestr("manifest.json", json.dumps({"files": {"db.sqlite3": metadata}, "version": 1}))
        result = self.run_backup("--restore", self.archive, self.restored)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("SHA-256", result.stderr)
        self.assertFalse(self.restored.exists())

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
