"""等候票與生成名額的契約。只使用記憶體中的票及模擬的串流供應商。"""
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client, RequestFactory, SimpleTestCase, TestCase
from django.urls import reverse

from accounts.models import CreditReservation, CreditTransaction
from audit.models import AiCallLog
from books.models import LlmModel
from chat.models import Conversation
from core import concurrency
from core.concurrency import GenerationSlots, SlotUnavailable
from core.models import SiteConfiguration
from core.testing import keep_database_connection

from . import queue


class TicketOrderTests(SimpleTestCase):
    path = "/api/messages/"

    def wait_for_slot(self, slots, user, ticket="join"):
        with self.assertRaises(SlotUnavailable) as denied:
            slots.acquire(user, ticket=ticket, path=self.path)
        return denied.exception.ticket

    def test_available_slots_are_reserved_in_order_and_cannot_be_taken_by_newcomers(self):
        slots = GenerationSlots(1, 1)
        release = slots.acquire(1)
        first = self.wait_for_slot(slots, 2)
        second = self.wait_for_slot(slots, 3)
        self.assertEqual(first["position"], 1)
        self.assertEqual(second["position"], 2)
        self.assertFalse(first["ready"])
        release()
        release()
        self.assertEqual(slots.active(), 0)
        self.assertTrue(slots.poll(2, first["token"])["ready"])
        self.assertFalse(slots.poll(3, second["token"])["ready"])
        self.assertEqual(self.wait_for_slot(slots, 3, second["token"]), second)
        self.assertIsNone(self.wait_for_slot(slots, 4, ticket=""))
        release_first = slots.acquire(2, ticket=first["token"], path=self.path)
        self.assertEqual(slots.waiting(), 1)
        self.assertEqual(slots.poll(3, second["token"])["position"], 1)
        release_first()
        self.assertTrue(slots.poll(3, second["token"])["ready"])
        slots.acquire(3, ticket=second["token"], path=self.path)()
        self.assertEqual((slots.active(), slots.waiting()), (0, 0))

    def test_individual_limit_preserves_place_without_blocking_other_people(self):
        slots = GenerationSlots(2, 1)
        release_a, release_b = slots.acquire(1), slots.acquire(2)
        ticket_a = self.wait_for_slot(slots, 1)
        ticket_c = self.wait_for_slot(slots, 3)
        self.assertIsNone(self.wait_for_slot(slots, 1))
        self.assertEqual(slots.waiting(), 2)
        release_b()
        self.assertFalse(slots.poll(1, ticket_a["token"])["ready"])
        self.assertTrue(slots.poll(3, ticket_c["token"])["ready"])
        release_c = slots.acquire(3, ticket=ticket_c["token"], path=self.path)
        release_a()
        self.assertTrue(slots.poll(1, ticket_a["token"])["ready"])
        self.assertEqual(slots.poll(1, ticket_a["token"], cancel=True), {"cancelled": True})
        release_c()

    @patch("core.concurrency.QUEUE_CAPACITY", 1)
    def test_queue_capacity_and_cancellation_free_the_next_ticket(self):
        slots = GenerationSlots(1, 0)
        release = slots.acquire(1)
        ticket = self.wait_for_slot(slots, 2)
        self.assertIsNone(self.wait_for_slot(slots, 3))
        slots.poll(2, ticket["token"], cancel=True)
        self.assertEqual(self.wait_for_slot(slots, 3)["position"], 1)
        release()

    def test_recap_form_can_claim_an_offer_only_for_its_original_path(self):
        slots = GenerationSlots(1, 1)
        release = slots.acquire(1)
        factory = RequestFactory()

        def send(path, token):
            request = factory.post(path, "ai_queue=" + token, content_type="application/x-www-form-urlencoded")
            return concurrency.acquire_generation_slot(2, request)

        with patch.object(concurrency, "slots", slots):
            with self.assertRaises(SlotUnavailable) as busy:
                send("/books/2/recap/", "join")
            token = busy.exception.ticket["token"]
            release()
            with self.assertRaises(SlotUnavailable) as wrong:
                send("/books/3/recap/", token)
            self.assertEqual(wrong.exception.scope, "expired")
            send("/books/2/recap/", token)()
        self.assertEqual((slots.active(), slots.waiting()), (0, 0))


class QueueApiTests(TestCase):
    def setUp(self):
        self.enterContext(keep_database_connection())
        cache.clear()
        self.addCleanup(cache.clear)
        config = SiteConfiguration.get()
        config.openrouter_api_key = "test-key"
        config.save()
        self.user = get_user_model().objects.create_user("waiting", birth_date="1990-01-01", credits=100)
        self.client.force_login(self.user)
        model = LlmModel.objects.create(name="test", vendor="test", openrouter_id="test/model", rate_per_kchars=10)
        self.chat = Conversation.objects.create(owner=self.user, model=model)
        self.url = reverse("api:conversation_messages", args=[self.chat.pk])
        self.control_url = reverse("api:generation_queue")
        self.slots = GenerationSlots(1, 1)
        self.enterContext(patch.object(concurrency, "slots", self.slots))
        self.enterContext(patch.object(queue, "slots", self.slots))
        self.provider = self.enterContext(patch("chat.responding.llm.stream_chat", return_value=iter(["回覆"])))
        self.release = self.slots.acquire(999)

    def send(self, ticket="join"):
        return self.client.post(
            self.url, {"text": "等待中的問題"}, content_type="application/json",
            HTTP_X_TEXERE_QUEUE=ticket,
        )

    def poll(self, token, action="poll", client=None):
        return (client or self.client).post(
            self.control_url, {"token": token, "action": action}, content_type="application/json",
        )

    def join(self):
        response = self.send()
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.json()["error"]["code"], "ai_busy")
        ticket = response.json()["error"]["queue"]
        self.assertEqual(set(ticket), {"token", "position", "ready"})
        self.assertFalse(ticket["ready"])
        self.assertNotContains(response, "等待中的問題", status_code=429)
        return ticket["token"]

    def assert_uncharged(self):
        self.user.refresh_from_db()
        self.chat.refresh_from_db()
        self.assertEqual(self.user.credits, 100)
        self.assertFalse(CreditReservation.objects.filter(user=self.user).exists())
        self.assertFalse(CreditTransaction.objects.filter(user=self.user).exists())
        self.assertFalse(AiCallLog.objects.filter(actor=self.user).exists())
        self.assertIsNone(self.chat.responding_at)
        self.assertFalse(self.chat.messages.exists())
        self.provider.assert_not_called()

    def assert_expired(self, response):
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error"]["code"], "ai_queue_expired")

    def test_only_owner_can_poll_or_cancel_and_cancelled_token_is_final(self):
        token = self.join()
        other = Client()
        other.force_login(get_user_model().objects.create_user("other", birth_date="1990-01-01"))
        self.assert_expired(self.poll(token, client=other))
        self.assert_expired(self.poll(token, "cancel", other))
        self.assertEqual(self.poll(token).json(), {"token": token, "position": 1, "ready": False})
        self.assertEqual(self.poll(token, "cancel").json(), {"cancelled": True})
        self.release()
        self.assert_expired(self.send(token))
        self.assert_expired(self.poll(token))
        self.assertEqual(self.slots.waiting(), 0)
        self.assert_uncharged()

    def test_poll_is_authenticated_post_with_csrf(self):
        token = self.join()
        self.assertEqual(self.client.get(self.control_url).status_code, 405)
        self.assertEqual(self.poll(token, client=Client()).status_code, 302)
        protected = Client(enforce_csrf_checks=True)
        protected.force_login(self.user)
        self.assertEqual(self.poll(token, "cancel", protected).status_code, 403)
        for invalid in (None, ["abc"], "", "z" * 65):
            self.assert_expired(self.poll(invalid))
        self.assert_expired(self.poll(token, "unknown"))
        self.assertEqual(self.poll(token).status_code, 200)
        self.assert_uncharged()

    @patch("core.concurrency.monotonic")
    def test_poll_renews_ttl_then_idle_ticket_expires_without_deduction(self, clock):
        ttl = concurrency.QUEUE_TTL
        clock.return_value = 0
        token = self.join()
        clock.return_value = ttl - 1
        self.assertEqual(self.poll(token).status_code, 200)
        clock.return_value = ttl + 1
        self.assertEqual(self.poll(token).status_code, 200)
        clock.return_value += ttl
        self.assert_expired(self.poll(token))
        self.release()
        self.assert_expired(self.send(token))
        self.assert_uncharged()

    def test_ticket_starts_only_once_and_replay_has_no_financial_effect(self):
        token = self.join()
        self.release()
        self.assertTrue(self.poll(token).json()["ready"])
        self.assert_uncharged()
        stream = self.send(token)
        self.assertEqual(stream.status_code, 200)
        self.assertEqual((self.slots.active(), self.slots.waiting()), (1, 0))
        list(stream.streaming_content)
        stream.close()
        self.provider.assert_called_once()
        self.assertEqual(self.slots.active(), 0)
        self.user.refresh_from_db()
        before = (self.user.credits, self.chat.messages.count(), CreditTransaction.objects.count())
        self.assertEqual(before[1], 2)
        self.assert_expired(self.send(token))
        self.user.refresh_from_db()
        self.assertEqual((self.user.credits, self.chat.messages.count(), CreditTransaction.objects.count()), before)
        self.provider.assert_called_once()
