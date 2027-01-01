import json
from datetime import timedelta
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.core.files.storage import FileSystemStorage
from django.core.management import call_command
from django.db import connection, transaction
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from core.media import cover_variants, prepare_cover_variants
from core.outbox import deliver_mail, drain_mail
from core.templatetags.sitetext import uploaded_srcset

from .metrics import health, last_sample, save_sample
from .models import MailJob, Snapshot
from .runtime import runtime


@override_settings(EMAIL_ENABLED=True, BACKGROUND_MAIL=True)
class MailTests(TransactionTestCase):
    def test_rollback_and_encrypted_payload(self):
        with transaction.atomic():
            self.assertTrue(deliver_mail("私密內容", "verification-token", "me@example.org"))
            transaction.set_rollback(True)
        self.assertFalse(MailJob.objects.exists())
        self.assertTrue(deliver_mail("私密內容", "verification-token", "me@example.org"))
        self.assertFalse(mail.outbox)
        payload = MailJob.objects.get().payload
        self.assertNotIn(b"verification-token", payload)
        self.assertNotIn(b"me@example.org", payload)
        self.assertEqual(drain_mail(), (1, 0))
        self.assertEqual(mail.outbox[0].body, "verification-token")
        self.assertEqual(drain_mail(), (0, 0))
        self.assertFalse(MailJob.objects.exists())

    def test_lease_retry_and_terminal_failure(self):
        deliver_mail("subject", "body", "me@example.org")

        def fail(*args, **kwargs):
            self.assertFalse(connection.in_atomic_block)
            self.assertGreater(MailJob.objects.get().due, timezone.now())
            return 0

        with patch("core.outbox.send_mail", side_effect=fail) as send:
            self.assertEqual(drain_mail(), (0, 1))
            self.assertEqual(drain_mail(), (0, 0))
            MailJob.objects.update(attempts=4, due=timezone.now())
            self.assertEqual(drain_mail(), (0, 1))
            self.assertEqual(send.call_count, 2)
        job = MailJob.objects.get()
        self.assertTrue(job.failed)
        self.assertEqual(job.payload, b"")
        self.assertEqual(health(None, timezone.now())["alerts"], 1)
        MailJob.objects.update(created_at=timezone.now() - timedelta(days=2))
        drain_mail()
        self.assertFalse(MailJob.objects.exists())


class MonitoringTests(TestCase):
    @patch("ops.metrics.psutil.cpu_percent", return_value=42)
    def test_scalar_metrics_and_superuser_scope(self, cpu):
        owner = get_user_model().objects.create_superuser("owner", birth_date="1990-01-01", password="pass")
        staff = get_user_model().objects.create_user("secondary", is_staff=True, birth_date="1990-01-01")
        now = timezone.now().replace(second=0, microsecond=0)
        with patch("ops.metrics.timezone.now", return_value=now):
            call_command("run_jobs", stdout=StringIO())
            save_sample()
        self.assertEqual(Snapshot.objects.count(), 1)
        sample = last_sample()
        self.assertNotIn(staff.username, json.dumps(sample.report))
        self.assertEqual(sample.report["cpu"], 42)
        self.assertIn("snapshot_stale", [
            item["key"] for item in health(sample, now + timedelta(hours=1))["metrics"] if item["alert"]
        ])
        self.client.force_login(owner)
        response = self.client.get(reverse("admin:index"))
        self.assertContains(response, 'id="operations-live"')
        self.assertContains(response, "42%")
        self.assertContains(response, reverse("admin:finops_dailyreport_changelist"))
        live = self.client.get(reverse("admin:operations_live"))
        self.assertIn("waiting", live.json())
        self.assertIn("no-store", live["Cache-Control"])
        self.client.force_login(staff)
        self.assertEqual(self.client.get(reverse("admin:operations_live")).status_code, 403)
        self.assertNotContains(self.client.get(reverse("admin:index")), 'id="operations-live"')
        cpu.assert_called_once()

    def test_cache_and_request_metrics_do_not_retain_raw_keys(self):
        before = runtime()
        cache.get("private-cache-key")
        cache.set("private-cache-key", False)
        self.assertIs(cache.get("private-cache-key"), False)
        cache.delete("private-cache-key")
        self.client.get("/books/")
        current = runtime()
        self.assertNotIn("private-cache-key", str(current))
        self.assertGreater(current["misses"], before["misses"])
        self.assertGreater(current["deletes"], before["deletes"])
        self.assertGreater(current["requests"], before["requests"])

    @override_settings(ADMINS=[("ops", "ops@example.org")], EMAIL_HOST="smtp.example.org")
    def test_timer_failure_does_not_require_database(self):
        with self.assertNumQueries(0):
            call_command("notify_job_failure", "texere-offsite-drill.service")
        self.assertIn("texere-offsite-drill.service", mail.outbox[0].subject)


class ThumbnailTests(TestCase):
    def test_backfill_preserves_original_and_only_advertises_present_files(self):
        from types import SimpleNamespace

        with TemporaryDirectory() as root:
            name = "covers/1/sample.webp"
            path = Path(root) / name
            path.parent.mkdir(parents=True)
            Image.new("RGB", (600, 900)).save(path)
            contents = path.read_bytes()
            storage = FileSystemStorage(location=root, base_url="/media/")
            field = SimpleNamespace(storage=storage, name=name, url=storage.url(name))
            self.assertEqual(uploaded_srcset(field), "")
            self.assertTrue(prepare_cover_variants(storage, name))
            self.assertFalse(prepare_cover_variants(storage, name))
            for width, asset in cover_variants(name):
                with Image.open(storage.path(asset)) as small:
                    self.assertEqual(small.size, (width, width * 3 // 2))
                self.assertIn(f"{storage.url(asset)} {width}w", uploaded_srcset(field))
            self.assertEqual(path.read_bytes(), contents)
