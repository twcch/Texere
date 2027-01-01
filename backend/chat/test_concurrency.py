"""對話回覆也受生成名額限制：名額用完回 429，不建立訊息、不預扣、不佔回覆權。"""
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from books.models import LlmModel
from core import concurrency
from core.models import SiteConfiguration
from core.testing import keep_database_connection

from .models import Conversation


class ChatConcurrencyTests(TestCase):
    def setUp(self):
        self.enterContext(keep_database_connection())
        cache.clear()
        self.addCleanup(cache.clear)
        config = SiteConfiguration.get()
        config.openrouter_api_key = "test-key"
        config.save()
        self.model = LlmModel.objects.create(name="test", vendor="test", openrouter_id="test/model", rate_per_kchars=10)
        self.user = get_user_model().objects.create_user("chat-slot", birth_date="1990-01-01", credits=100)
        self.conversation = Conversation.objects.create(owner=self.user, model=self.model)
        self.client.force_login(self.user)
        self.url = reverse("api:conversation_messages", args=[self.conversation.pk])

    def test_exhausted_slots_refuse_the_reply_cleanly(self):
        slots = concurrency.GenerationSlots(global_limit=1, per_user_limit=0)
        with patch.object(concurrency, "slots", slots):
            slots.acquire(999)
            with patch("chat.responding.llm.stream_chat") as provider:
                response = self.client.post(self.url, {"text": "你好"}, content_type="application/json")
            provider.assert_not_called()
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.json()["error"]["code"], "ai_busy")
        self.user.refresh_from_db()
        self.conversation.refresh_from_db()
        self.assertEqual(self.user.credits, 100)
        self.assertFalse(self.conversation.messages.exists())
        self.assertIsNone(self.conversation.responding_at)

    def test_slot_is_released_after_the_reply_stream_closes(self):
        slots = concurrency.GenerationSlots(global_limit=1, per_user_limit=0)
        with patch.object(concurrency, "slots", slots):
            with patch("chat.responding.llm.stream_chat", return_value=iter(["回覆"])):
                response = self.client.post(self.url, {"text": "你好"}, content_type="application/json")
                self.assertEqual(response.status_code, 200)
                self.assertEqual(slots.active(), 1)
                list(response.streaming_content)
                response.close()
            self.assertEqual(slots.active(), 0)

    def test_response_constructor_failure_withdraws_unread_reply_and_releases_slot(self):
        slots = concurrency.GenerationSlots(global_limit=1, per_user_limit=0)
        with patch.object(concurrency, "slots", slots):
            with patch("chat.api.event_stream_response", side_effect=RuntimeError("response")):
                with self.assertRaisesRegex(RuntimeError, "response"):
                    self.client.post(self.url, {"text": "你好"}, content_type="application/json")
            self.assertEqual(slots.active(), 0)
        self.user.refresh_from_db()
        self.conversation.refresh_from_db()
        self.assertEqual(self.user.credits, 100)
        self.assertFalse(self.conversation.messages.exists())
        self.assertIsNone(self.conversation.responding_at)
