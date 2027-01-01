"""降低 SQLite 寫入量時，仍保留重要操作、失敗、統計及查詢關聯。"""
from unittest.mock import patch

from django.core.cache import cache, caches
from django.http import HttpResponse
from django.test import RequestFactory, TestCase, override_settings
from django.urls import resolve

from accounts.models import User

from .ai_log import start_call
from .middleware import ActivityLogMiddleware
from .models import ActivityLog, AiCallLog


@override_settings(AUDIT_BROWSE_SECONDS=60)
class BrowseAuditTests(TestCase):
    def setUp(self):
        caches["browse"].clear()
        self.addCleanup(caches["browse"].clear)
        self.factory = RequestFactory()

    def visit(self, path="/", *, actor=None, method="get", status=200, address="127.0.0.1"):
        request = getattr(self.factory, method)(path, REMOTE_ADDR=address)
        request.resolver_match = resolve(request.path)
        request.user = actor
        response = ActivityLogMiddleware(lambda request: HttpResponse(status=status))(request)
        return response["X-Request-ID"]

    def test_duplicate_only_within_the_same_visitor_path_and_window(self):
        ids = {self.visit() for _ in range(10)}
        self.assertEqual(len(ids), 10)
        self.assertEqual(ActivityLog.objects.count(), 1)
        self.visit("/books/")
        self.visit(address="127.0.0.2")
        self.visit(actor=User.objects.create_user("member", birth_date="1990-01-01"))
        with patch("django.core.cache.backends.locmem.time.time", return_value=4000000000):
            self.visit()
        self.assertEqual(ActivityLog.objects.count(), 5)

    def test_failures_writes_auth_and_queries_are_kept(self):
        for _ in range(2):
            self.visit("/login/")
            self.visit("/books/?q=novel")
            self.visit("/", status=403)
            self.visit("/my/books/", method="post")
        self.assertEqual(ActivityLog.objects.count(), 8)

    def test_failed_insert_does_not_prevent_a_retry(self):
        with patch("audit.middleware.log_event", return_value=None):
            self.visit()
        self.visit()
        self.assertEqual(ActivityLog.objects.count(), 1)

    def test_studio_sync_coalesces_only_successful_polls_per_chapter(self):
        actor = User.objects.create_user("writer", birth_date="1990-01-01")
        path = "/api/books/8/chapters/5/sync/"
        self.visit(path, actor=actor)
        self.visit(path, actor=actor)
        self.visit(path, actor=actor, status=404)
        self.visit("/api/books/8/chapters/6/sync/", actor=actor)
        events = ActivityLog.objects.filter(actor=actor, action="chapter.synced")
        self.assertEqual(events.count(), 3)
        self.assertEqual(events.filter(succeeded=False).count(), 1)

    @override_settings(AUDIT_BROWSE_SECONDS=0)
    def test_interval_zero_restores_individual_records(self):
        self.visit()
        self.visit()
        self.assertEqual(ActivityLog.objects.count(), 2)

    def test_missing_browse_cache_falls_back_to_logging_individually(self):
        with override_settings(CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}):
            self.visit()
            self.visit()
        self.assertEqual(ActivityLog.objects.count(), 2)


@override_settings(AI_LOG_CONTENT=False)
class SummaryLoggingTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_only_counts_and_status_are_persisted(self):
        recorder = start_call(purpose=AiCallLog.Purpose.CHAT, target_repr="私人對話")
        with self.assertNumQueries(0):
            recorder.request_sent(endpoint="私人網址", payload={
                "messages": [{"role": "user", "content": "私人提示"}], "extra": "私人設定",
            }, streaming=True)
            recorder.append_delta("私人")
            recorder.append_delta("內容")
            recorder.response_received(meta={"usage": {"total_tokens": 20, "text": "私人欄位"}})
        recorder.finish(charged_credits=7, meta={"details": "私人內容"})
        row = AiCallLog.objects.get()
        self.assertEqual(row.status, AiCallLog.Status.SUCCEEDED)
        self.assertEqual((row.prompt_chars, row.message_count, row.response_chars), (4, 1, 4))
        self.assertEqual((row.charged_credits, row.stream_chunks, row.streaming), (7, 2, True))
        self.assertEqual(row.response_meta, {"content_saved": False, "usage": {"total_tokens": 20}})
        self.assertNotIn("私人", str(row.__dict__))

    def test_final_response_replaces_stream_and_errors_are_redacted(self):
        recorder = start_call(purpose=AiCallLog.Purpose.CHAPTER_GENERATION)
        recorder.append_delta("未完成的輸出")
        recorder.response_received(text="全文")
        recorder.failed(ValueError("私人訊息"), http_status=503)
        row = AiCallLog.objects.get()
        self.assertEqual((row.status, row.http_status), (AiCallLog.Status.FAILED, 503))
        self.assertEqual((row.response_chars, row.response_text), (2, ""))
        self.assertEqual((row.error_type, row.error_message), ("ValueError", ""))

    def test_whitespace_remains_unsuccessful(self):
        recorder = start_call(purpose=AiCallLog.Purpose.CHAT)
        recorder.finish(response_text="  ")
        self.assertEqual(AiCallLog.objects.get().status, AiCallLog.Status.FAILED)
