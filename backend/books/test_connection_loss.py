"""等模型寫字的幾分鐘裡資料庫重啟過：連線斷了，正文、扣點與退款仍要收得回來。"""
import json
from datetime import timedelta
from unittest.mock import Mock, patch

from django.core.cache import cache
from django.db import connection
from django.test import RequestFactory, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from audit.models import AiCallLog
from books import services
from books.api import generations
from books.endpoints import generation
from books.models import Book, Chapter, LlmModel
from books.utils import count_chars
from core.models import SiteConfiguration


def lose_connection():
    """由另一條連線切斷目前這一條，和資料庫重啟時相同：用戶端要到下一次查詢才會發現。"""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_backend_pid()")
        pid = cursor.fetchone()[0]
    other = connection.copy()
    try:
        with other.cursor() as cursor:
            cursor.execute("SELECT pg_terminate_backend(%s, 5000)", [pid])
    finally:
        other.close()


class ConnectionLossTests(TransactionTestCase):
    """用真的連線（不包在測試交易裡）才看得到斷線之後的行為。"""

    BEFORE, AFTER = "斷線前已經送到眼前的正文。", "斷線之後模型繼續寫的正文。"

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.addCleanup(connection.close)   # 沒通過時別把死連線留給下一個測試
        config = SiteConfiguration.get()
        config.openrouter_api_key, config.ai_log_enabled, config.default_chapter_chars = "test-key", True, 1000
        config.save()
        self.model = LlmModel.objects.create(name="模型", vendor="T", openrouter_id="t/m", rate_per_kchars=100)
        self.user = User.objects.create_user(username="author", birth_date="1990-01-01", credits=1000)
        self.book = Book.objects.create(owner=self.user, title="書", default_model=self.model)

    def generate(self, stream, *, content="", stop_after=None, mode="rewrite"):
        """跑一次生成並重新讀取章節與會員，回傳推給瀏覽器的事件；stop_after 是作者看到幾段之後按停止。"""
        self.chapter = Chapter.objects.create(
            book=self.book, order=1, title="一", content=content, word_count=count_chars(content),
            status=Chapter.Status.DONE if content else Chapter.Status.DRAFT,
        )
        request = RequestFactory().post("/", json.dumps({"mode": mode}), content_type="application/json")
        request.user = User.objects.get(pk=self.user.pk)
        events = []
        with patch("books.api.services.stream_chat", side_effect=stream):
            response = generations(request, self.book.pk, self.chapter.pk)
            for part in response.streaming_content:
                events.append(json.loads(part.decode().removeprefix("data: ")))
                if len(events) == stop_after:
                    break
            response.close()
        connection.close()   # 下一個請求會拿到新連線
        self.chapter.refresh_from_db()
        self.user.refresh_from_db()
        return events

    def assert_billed_for(self, text):
        """扣的點數、帳本與實際交付的字數一致，沒有卡住的預扣。"""
        cost = self.model.cost_for_chars(count_chars(text))
        self.assertGreater(cost, 0)
        self.assertEqual(self.user.credits, 1000 - cost)
        self.assertEqual(list(self.user.transactions.values_list("delta", flat=True)), [-cost])

    def test_refreshing_the_claim_on_a_lost_connection_still_saves_and_bills_the_chapter(self):
        def stream(*args, **kwargs):
            yield self.BEFORE
            lose_connection()
            yield self.AFTER   # 每一段都會更新佔用時間：第一個碰到死連線的就是它

        for content in ("", "原本已完成的舊稿。"):
            with self.subTest(content=content), patch.object(generation, "CLAIM_REFRESH", timedelta(0)):
                self.user.transactions.all().delete()
                User.objects.filter(pk=self.user.pk).update(credits=1000)
                Chapter.objects.all().delete()
                events = self.generate(stream, content=content, mode="expand" if content else "rewrite")
                self.assertTrue(events[-1].get("done"), events[-1])
                self.assertEqual(self.chapter.status, Chapter.Status.DONE)
                self.assertTrue(self.chapter.content.startswith(self.BEFORE + self.AFTER))
                self.assert_billed_for(self.chapter.content)

    def test_the_claim_keeps_being_refreshed_on_the_new_connection(self):
        """斷線那一次沒更新到，之後要接得上：否則寫超過十分鐘又會被別的分頁當成中斷收回。"""
        seen = []

        def stream(*args, **kwargs):
            yield self.BEFORE
            lose_connection()
            yield self.AFTER
            stale = timezone.now() - timedelta(minutes=30)
            Chapter.objects.update(updated_at=stale)
            yield self.AFTER
            seen.append(Chapter.objects.get().updated_at > stale)

        with patch.object(generation, "CLAIM_REFRESH", timedelta(0)):
            self.generate(stream, mode="rewrite")
        self.assertTrue(seen and seen[0])

    def test_stopping_after_a_lost_connection_keeps_and_bills_the_delivered_part(self):
        def stream(*args, **kwargs):
            yield self.BEFORE
            lose_connection()
            yield self.AFTER

        self.generate(stream, stop_after=2)
        self.assertEqual(self.chapter.status, Chapter.Status.DRAFT)
        self.assertEqual(self.chapter.content, self.BEFORE + self.AFTER)
        self.assert_billed_for(self.chapter.content)
        self.assertEqual(AiCallLog.objects.get().status, AiCallLog.Status.DISCONNECTED)

    def test_a_model_error_after_a_lost_connection_keeps_and_bills_the_delivered_part(self):
        def stream(*args, **kwargs):
            yield self.BEFORE
            lose_connection()
            raise services.LlmError("模型中斷")

        events = self.generate(stream)
        self.assertIn("error", events[-1])
        self.assertEqual(self.chapter.status, Chapter.Status.DRAFT)
        self.assertEqual(self.chapter.content, self.BEFORE)
        self.assert_billed_for(self.chapter.content)
        self.assertEqual(AiCallLog.objects.get().status, AiCallLog.Status.FAILED)

    def test_a_connection_lost_before_the_next_round_does_not_lose_the_chapter(self):
        """字數不足會自動續寫：上一輪的 AI 記錄結案是斷線後的第一個資料庫動作。"""
        rounds = iter([[self.BEFORE], [self.AFTER], []])

        def stream(*args, record, **kwargs):
            parts = next(rounds)
            for part in parts:
                record.append_delta(part)
                yield part
            if parts == [self.BEFORE]:
                lose_connection()

        events = self.generate(stream)
        self.assertTrue(events[-1].get("done"), events[-1])
        self.assertEqual(self.chapter.status, Chapter.Status.DONE)
        self.assertIn(self.BEFORE, self.chapter.content)
        self.assertIn(self.AFTER, self.chapter.content)
        self.assert_billed_for(self.chapter.content)
        self.assertEqual(set(AiCallLog.objects.values_list("status", flat=True)), {AiCallLog.Status.SUCCEEDED})

    def fill_after_losing_the_connection(self, status, body):
        """AI 補完一次回傳整份結果，不走串流；模型回應的當下資料庫連線已經斷了。"""
        def send(*args, **kwargs):
            lose_connection()
            return Mock(status_code=status, json=Mock(return_value=body))

        self.chapter = Chapter.objects.create(book=self.book, order=1, title="一", prompt="原本的提示")
        self.client.force_login(self.user)
        with patch("books.services._post", side_effect=send):
            response = self.client.post(
                reverse("api:prompt_suggestions", args=[self.book.pk, self.chapter.pk]),
                json.dumps({"instruction": "補完", "labels": [], "values": []}), content_type="application/json",
            )
        self.chapter.refresh_from_db()
        self.user.refresh_from_db()
        return response

    def test_a_fill_answered_after_a_lost_connection_is_saved_and_billed(self):
        reply = json.dumps({"fields": [], "supplement": "模型補上的提示"})
        response = self.fill_after_losing_the_connection(200, {"choices": [{"message": {"content": reply}}]})
        self.assertEqual(response.status_code, 201)
        self.assertEqual(self.chapter.prompt, "模型補上的提示")
        self.assert_billed_for("模型補上的提示")

    def test_a_fill_that_fails_after_a_lost_connection_is_refunded(self):
        response = self.fill_after_losing_the_connection(503, {})
        self.assertEqual(response.status_code, 502)
        self.assertEqual((self.chapter.prompt, self.user.credits), ("原本的提示", 1000))
        self.assertFalse(self.user.transactions.exists())
        self.assertEqual(AiCallLog.objects.get().status, AiCallLog.Status.FAILED)
