"""生成名額用完時回 429 且不預扣、不搶佔；串流關閉後釋放名額。"""
import json
from unittest.mock import patch

from django.core.cache import cache
from django.db import DatabaseError
from django.test import RequestFactory, TestCase

from accounts.models import User
from audit.models import AiCallLog
from books.api import generations
from books.models import Book, Chapter, LlmModel
from books.revision_models import ChapterRevision
from books.revisions import RevisionStorageError
from core import concurrency
from core.models import SiteConfiguration
from core.testing import keep_database_connection


class GenerationConcurrencyTests(TestCase):
    def setUp(self):
        self.enterContext(keep_database_connection())
        cache.clear()
        self.addCleanup(cache.clear)
        config = SiteConfiguration.get()
        config.openrouter_api_key = "test-key"
        config.save()
        self.user = User.objects.create_user(birth_date="1990-01-01", username="slot-author", credits=1000)
        self.model = LlmModel.objects.create(name="模型", vendor="Test", openrouter_id="test/slot", rate_per_kchars=10)
        self.book = Book.objects.create(owner=self.user, title="名額測試", default_model=self.model)
        self.chapter = Chapter.objects.create(book=self.book, order=1, title="章", content="", status=Chapter.Status.DRAFT)

    def response(self):
        request = RequestFactory().post("/api/generate/", data="{}", content_type="application/json")
        request.user = self.user
        return generations(request, self.book.pk, self.chapter.pk)

    def test_exhausted_slots_refuse_without_reserving_credits_or_claiming_the_chapter(self):
        Chapter.objects.filter(pk=self.chapter.pk).update(content="保留的原稿", word_count=5)
        self.chapter.refresh_from_db()
        updated_at = self.chapter.updated_at
        slots = concurrency.GenerationSlots(global_limit=5, per_user_limit=1)
        with patch.object(concurrency, "slots", slots):
            slots.acquire(self.user.pk)
            with patch("books.services.stream_chat") as provider:
                response = self.response()
            provider.assert_not_called()
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response["Retry-After"], "15")
        self.assertEqual(json.loads(response.content)["error"]["code"], "ai_busy")
        self.chapter.refresh_from_db()
        self.user.refresh_from_db()
        self.assertEqual(self.chapter.status, Chapter.Status.DRAFT)
        self.assertEqual(self.chapter.generation_token, "")
        self.assertEqual(self.chapter.updated_at, updated_at)
        self.assertFalse(ChapterRevision.objects.exists())
        self.assertEqual(self.user.credits, 1000)
        self.assertFalse(AiCallLog.objects.exists())

    def test_revision_failure_releases_the_slot_without_claiming_or_reserving(self):
        slots = concurrency.GenerationSlots(global_limit=1, per_user_limit=1)
        with patch.object(concurrency, "slots", slots), patch(
            "books.application.generation.claim.save_revision", side_effect=RevisionStorageError("failed"),
        ):
            response = self.response()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(slots.active(), 0)
        self.chapter.refresh_from_db()
        self.user.refresh_from_db()
        self.assertEqual(self.chapter.status, Chapter.Status.DRAFT)
        self.assertEqual(self.user.credits, 1000)

    def test_reservation_failure_rolls_back_the_debit_and_releases_claim_and_slot(self):
        slots = concurrency.GenerationSlots(global_limit=1, per_user_limit=1)
        reserve = User.reserve_credits

        def fail_after_reserving(user, amount):
            self.assertTrue(reserve(user, amount))
            raise DatabaseError("reservation failed")

        with patch.object(concurrency, "slots", slots), patch.object(
            User, "reserve_credits", fail_after_reserving,
        ), self.assertRaises(DatabaseError):
            self.response()
        self.assertEqual(slots.active(), 0)
        self.chapter.refresh_from_db()
        self.user.refresh_from_db()
        self.assertEqual(self.chapter.status, Chapter.Status.DRAFT)
        self.assertEqual(self.chapter.generation_token, "")
        self.assertEqual(self.user.credits, 1000)
        self.assertFalse(AiCallLog.objects.exists())

    def test_failure_after_the_hold_refunds_it_and_releases_claim_and_slot(self):
        """預扣成立後、串流還沒交出去就出錯：點數要退回，章節要放回原狀，名額也要釋放。"""
        slots = concurrency.GenerationSlots(global_limit=1, per_user_limit=1)

        def fail_with_the_hold_in_place(**kwargs):
            self.user.refresh_from_db()
            self.assertLess(self.user.credits, 1000)
            raise DatabaseError("record failed")

        with patch.object(concurrency, "slots", slots), patch(
            "books.application.generation.session.start_call", side_effect=fail_with_the_hold_in_place,
        ), self.assertRaisesMessage(DatabaseError, "record failed"):
            self.response()
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 1000)
        self.assertFalse(self.user.transactions.exists())
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.status, Chapter.Status.DRAFT)
        self.assertEqual(self.chapter.generation_token, "")
        self.assertEqual(slots.active(), 0)

    def test_slot_is_released_when_the_stream_closes(self):
        slots = concurrency.GenerationSlots(global_limit=5, per_user_limit=1)
        with patch.object(concurrency, "slots", slots):
            with patch("books.services.stream_chat", return_value=iter(["正文"])):
                response = self.response()
                self.assertEqual(slots.active(self.user.pk), 1)
                list(response.streaming_content)
                response.close()
            self.assertEqual(slots.active(), 0)
            # 名額釋放後同一位會員可以再生成。
            with patch("books.services.stream_chat", return_value=iter(["續"])):
                second = self.response()
                self.assertEqual(second.status_code, 200)
                second.close()
            self.assertEqual(slots.active(), 0)

    def test_unconsumed_response_close_releases_the_slot_too(self):
        slots = concurrency.GenerationSlots(global_limit=5, per_user_limit=1)
        with patch.object(concurrency, "slots", slots):
            with patch("books.services.stream_chat"):
                response = self.response()
                self.assertEqual(slots.active(), 1)
                response.close()
            self.assertEqual(slots.active(), 0)
