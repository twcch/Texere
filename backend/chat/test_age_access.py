"""限制級作品不能從對話清單、歷史訊息或解除掛書繞過年齡限制。"""
import json
from datetime import date
from unittest.mock import patch

from django.core.cache import cache
from django.test import RequestFactory, TestCase
from django.urls import reverse

from accounts.models import User
from books.age_access import AgeRestricted
from books.models import Book, Genre, LlmModel
from core.models import SiteConfiguration

from .models import Conversation, Message
from .responding import prepare_reply


class ChatAgeAccessTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        clock = patch("accounts.models.timezone.localdate", return_value=date(2026, 9, 30))
        clock.start()
        self.addCleanup(clock.stop)
        self.user = User.objects.create_user("young-author", birth_date="2010-01-01", credits=100)
        self.genre = Genre.objects.create(name="18 禁")
        self.book = Book.objects.create(owner=self.user, title="HIDDEN_ADULT_BOOK", genre=self.genre)
        self.regular = Book.objects.create(owner=self.user, title="VISIBLE_ORDINARY_BOOK")
        self.conversation = Conversation.objects.create(owner=self.user, book=self.book, title="HIDDEN_ADULT_CHAT")
        Message.objects.create(conversation=self.conversation, role="assistant", content="HIDDEN_ADULT_MESSAGE")
        self.ordinary = Conversation.objects.create(owner=self.user, book=self.regular, title="VISIBLE_ORDINARY_CHAT")
        self.model = LlmModel.objects.create(name="fake-model", openrouter_id="fake/model", rate_per_kchars=1)
        self.config = SiteConfiguration.get()
        self.config.chat_enabled = True
        self.config.openrouter_api_key = "fake-test-key"
        self.config.save()
        self.client.force_login(self.user)

    def test_session_omits_restricted_book_and_conversation_titles(self):
        response = self.client.get(reverse("api:chat_session"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.regular.title)
        self.assertContains(response, self.ordinary.title)
        for text in (self.book.title, self.conversation.title, "HIDDEN_ADULT_MESSAGE"):
            self.assertNotContains(response, text)

    def test_reading_history_and_detaching_book_are_denied_before_charging(self):
        response = self.client.get(reverse("api:conversation", args=[self.conversation.pk]))
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["error"]["code"], "age_restricted")
        for book_id in (None, self.regular.pk):
            response = self.client.post(
                reverse("api:conversation_messages", args=[self.conversation.pk]),
                json.dumps({"text": "繼續", "book_id": book_id}), content_type="application/json",
            )
            self.assertEqual(response.status_code, 403)
            self.assertNotContains(response, "HIDDEN_ADULT_MESSAGE", status_code=403)
        self.user.refresh_from_db()
        self.conversation.refresh_from_db()
        self.assertEqual(self.user.credits, 100)
        self.assertEqual(self.conversation.book_id, self.book.pk)
        self.assertIsNone(self.conversation.responding_at)
        self.assertEqual(self.conversation.messages.count(), 1)

    def test_attaching_restricted_book_to_a_new_conversation_is_denied(self):
        before = Conversation.objects.count()
        response = self.client.post(
            reverse("api:conversations"), json.dumps({"book_id": self.book.pk}), content_type="application/json",
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(Conversation.objects.count(), before)

    def test_service_also_checks_prior_and_new_book_before_reserving_credits(self):
        request = RequestFactory().post("/api/chat/")
        request.user = self.user
        for conversation, book in ((self.conversation, None), (self.ordinary, self.book)):
            with self.subTest(conversation=conversation.pk), self.assertRaises(AgeRestricted):
                prepare_reply(
                    request=request, conversation=conversation, book=book, model=self.model,
                    question="繼續", config=self.config,
                )
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 100)
        self.assertFalse(Conversation.objects.filter(responding_at__isnull=False).exists())

    def test_eligible_reader_retains_access_and_other_users_still_get_404(self):
        self.user.birth_date = date(1990, 1, 1)
        self.user.save(update_fields=["birth_date"])
        response = self.client.get(reverse("api:conversation", args=[self.conversation.pk]))
        self.assertContains(response, "HIDDEN_ADULT_MESSAGE")
        other = User.objects.create_user("other-young", birth_date="2010-01-01")
        self.client.force_login(other)
        response = self.client.get(reverse("api:conversation", args=[self.conversation.pk]))
        self.assertEqual(response.status_code, 404)
