"""只使用本機自建資料及 HTTP/SMTP 替身，驗證獨立監測與加密異地回讀。"""
import hashlib
import importlib.util
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from contextlib import closing, redirect_stdout
from datetime import datetime, timedelta, timezone
from email.message import Message
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import skipUnless
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.test import SimpleTestCase


def load_script(name):
    spec = importlib.util.spec_from_file_location(name, settings.PROJECT_ROOT / "deploy" / f"{name}.py")
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    return script


monitor = load_script("texere-monitor")
backup = load_script("texere-sqlite")


def response(body, mime="application/json", status=200):
    stream = BytesIO(body if isinstance(body, bytes) else json.dumps(body).encode())
    stream.status = status
    stream.headers = Message()
    stream.headers["Content-Type"] = mime
    return stream


class OffsiteTests(SimpleTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.key = self.root / "identity"
        self.enterContext(patch.dict(os.environ, TEXERE_BACKUP_IDENTITY=str(self.key)))
        self.metadata = self.enterContext(patch.object(backup.http.client, "HTTPConnection"))
        self.cloud = self.enterContext(patch.object(backup.http.client, "HTTPSConnection"))
        self.metadata.return_value.getresponse.return_value = response({"access_token": "test-only"})
        self.filename = datetime.now(timezone.utc).strftime("db-%Y%m%dT%H%M%SZ.zip.age")
        self.item = {"name": "site/" + self.filename, "generation": "123456", "size": "100"}

    @skipUnless(shutil.which("age") and shutil.which("age-keygen"), "需安裝 age 才能驗證異地加密演練")
    def test_downloads_exact_generation_then_decrypts_and_verifies_database_and_media(self):
        subprocess.run(["age-keygen", "-o", self.key], capture_output=True, check=True)
        database = self.root / "demo.sqlite3"
        with closing(sqlite3.connect(database)) as db:
            db.executescript("""
                CREATE TABLE accounts_user (avatar TEXT);
                CREATE TABLE books_book (cover_image TEXT);
                CREATE TABLE books_chapter (id INTEGER);
                CREATE TABLE payments_paymentorder (id INTEGER);
                INSERT INTO accounts_user VALUES ('one.webp');
            """)
        media = self.root / "media"
        media.mkdir()
        (media / "one.webp").write_bytes(b"media")
        archive = self.root / self.filename
        subprocess.run(
            [sys.executable, "-I", backup.__file__, "create", database, media, archive],
            capture_output=True, check=True,
        )
        self.item["size"] = str(archive.stat().st_size)
        self.cloud.return_value.getresponse.side_effect = [
            response({"items": [dict(self.item, name="site/unrelated.zip.age")], "nextPageToken": "next"}),
            response({"items": [self.item]}),
            response(archive.read_bytes()),
        ]
        with redirect_stdout(StringIO()) as log:
            backup.cloud_drill("bucket-name", "site")
        self.assertIn("還原演練通過", log.getvalue())
        self.assertNotIn("test-only", log.getvalue())
        self.assertIn("1 個媒體檔", log.getvalue())
        self.metadata.assert_called_once_with("metadata.google.internal", timeout=10)
        calls = self.cloud.return_value.request.call_args_list
        self.assertIn("pageToken=next", calls[1].args[1])
        self.assertTrue(calls[2].args[1].endswith(f"site%2F{self.filename}?alt=media&generation=123456"))
        self.assertEqual(calls[2].kwargs["headers"]["Authorization"], "Bearer test-only")
        self.assertEqual(self.cloud.call_args.args[0], "storage.googleapis.com")
        self.assertTrue(archive.is_file())

    def test_missing_stale_and_truncated_objects_stop_without_fallback_to_local(self):
        self.key.touch(mode=0o600)
        old = (datetime.now(timezone.utc) - timedelta(days=4)).strftime("site/db-%Y%m%dT%H%M%SZ.zip.age")
        for pages, reason in (
            ([response({})], "48 小時"),
            ([response({"items": [dict(self.item, name=old)]})], "48 小時"),
            ([response({"items": [self.item]}), response(b"short")], "下載不完整"),
            ([response({}, status=403)], "HTTP 403"),
            ([response({}, status=302)], "HTTP 302"),
        ):
            self.metadata.return_value.getresponse.return_value = response({"access_token": "test-only"})
            self.cloud.return_value.getresponse.side_effect = pages
            with self.subTest(reason=reason), self.assertRaisesRegex(SystemExit, reason):
                backup.cloud_drill("bucket-name", "site")


class ExternalMonitorTests(SimpleTestCase):
    def setUp(self):
        self.origin = "https://stories.example.org"
        self.https = self.enterContext(patch.object(monitor.http.client, "HTTPSConnection"))
        self.expiry = self.enterContext(patch.object(monitor.ssl, "cert_time_to_seconds", return_value=time.time() + 864000))
        self.conn = self.https.return_value
        self.status = {"status": "ok", "checks": {"database": "ok", "cache": "ok"}}
        self.css = b"body{}"
        digest = hashlib.sha256(self.css).hexdigest()[:12]
        self.path = f"/static/css/texere.css?v={digest}"
        self.html = f'<link rel="stylesheet" href="{self.path}">'.encode()

    def test_checks_only_same_origin_healthy_content_with_matching_css(self):
        self.conn.getresponse.side_effect = [
            response(self.status), response(self.html, "text/html"), response(self.css, "text/css"),
        ]
        with patch.object(sys, "argv", ["monitor", "--origin", self.origin, "--check-only"]), \
                patch.object(monitor, "send_alert") as notify, patch.object(monitor.signal, "signal"), \
                patch.object(monitor.signal, "alarm"), redirect_stdout(StringIO()):
            self.assertEqual(monitor.main(), 0)
            notify.assert_not_called()
        self.assertEqual([call.args[1] for call in self.conn.request.call_args_list], ["/healthz", "/", self.path])
        self.assertEqual(self.https.call_args.args, ("stories.example.org", 443))

    def test_fails_on_expiry_connection_errors_redirects_and_wrong_content(self):
        for reason, replies in (
            ("HTTP 302", [response({}, status=302)]),
            ("健康檢查", [response({"status": "error"})]),
            ("首頁", [response(self.status), response(b"placeholder", "text/html")]),
            ("樣式表", [response(self.status), response(self.html, "text/html"), response(b"wrong", "text/css")]),
            ("TimeoutError", [TimeoutError("private")]),
        ):
            self.conn.getresponse.side_effect = replies
            with self.subTest(reason=reason), self.assertRaisesRegex(monitor.Unhealthy, reason):
                monitor.check_site(self.origin, 2)
        self.expiry.return_value = time.time() + 86399
        self.conn.getresponse.side_effect = [
            response(self.status), response(self.html, "text/html"), response(self.css, "text/css"),
        ]
        with self.assertRaisesRegex(monitor.Unhealthy, "憑證"):
            monitor.check_site(self.origin, 2)
        for origin in ("http://site.test", "https://user@site.test", "https://site.test/admin"):
            with self.assertRaises(SystemExit):
                monitor.parse_origin(origin)
        with self.assertRaisesRegex(monitor.Unhealthy, "超過 30 秒"):
            monitor.deadline()

    def test_alerts_are_deduplicated_and_recovery_notified_only_after_successful_delivery(self):
        with TemporaryDirectory() as tmp, patch.object(monitor, "send_alert") as notify:
            folder = Path(tmp)
            monitor.alert_on_change(folder, self.origin, "")
            notify.assert_not_called()
            notify.side_effect = OSError
            with self.assertRaises(OSError):
                monitor.alert_on_change(folder, self.origin, "故障")
            self.assertFalse(list(folder.iterdir()))
            notify.side_effect = None
            monitor.alert_on_change(folder, self.origin, "故障")
            monitor.alert_on_change(folder, self.origin, "故障")
            self.assertEqual(notify.call_count, 2)
            with patch.object(monitor.time, "time", return_value=time.time() + 7 * 3600):
                monitor.alert_on_change(folder, self.origin, "故障")
            monitor.alert_on_change(folder, self.origin, "")
            monitor.alert_on_change(folder, self.origin, "")
            self.assertEqual(notify.call_count, 4)
            notify.assert_called_with(self.origin, "")

    def test_starttls_precedes_login(self):
        env = {
            "MONITOR_SMTP_HOST": "smtp.example.org", "MONITOR_SMTP_PORT": "587",
            "MONITOR_SMTP_USER": "test", "MONITOR_SMTP_PASSWORD": "temporary",
            "MONITOR_FROM": "site@example.org", "MONITOR_TO": "ops@example.org",
        }
        server = MagicMock()
        server.send_message.return_value = {}
        with patch.dict(os.environ, env), patch.object(monitor.smtplib, "SMTP", return_value=server):
            monitor.send_alert(self.origin, "故障")
        self.assertEqual([call[0] for call in server.method_calls], ["starttls", "login", "send_message"])
