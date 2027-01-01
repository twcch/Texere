"""回覆服務在準備失敗、尚未讀取及中途斷線時，都必須收回預扣與回覆權。"""
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import DatabaseError
from django.test import RequestFactory, TestCase
from django.utils import timezone

from accounts.models import CreditReservation
from accounts.reservations import recover_expired
from audit.models import AiCallLog
from books.llm.contracts import LlmError
from books.models import LlmModel
from core.models import SiteConfiguration
from core.streaming import event_stream_response
from core.testing import keep_database_connection
from core.texts import site_text

from .models import RESPONSE_CLAIM_TIMEOUT, Conversation, Message
from .responding import InsufficientCredits, ReplyBusy, prepare_reply


class ReplyLifecycleTests(TestCase):
    def setUp(self):
        self.enterContext(keep_database_connection())
        cache.clear()
        self.config = SiteConfiguration.get()
        self.config.chat_estimate_chars = 1000
        self.config.openrouter_api_key = "test-key"
        self.model = LlmModel.objects.create(
            name="test", vendor="test", openrouter_id="test/model", rate_per_kchars=10,
        )
        self.user = get_user_model().objects.create_user("lifecycle", birth_date="1990-01-01", credits=100)
        self.conversation = Conversation.objects.create(owner=self.user, model=self.model)
        self.request = RequestFactory().post("/api/chat/")
        self.request.user = self.user

    def prepare(self):
        return prepare_reply(
            request=self.request, conversation=self.conversation, model=self.model,
            book=None, question="hello", config=self.config,
        )

    def assert_released(self, balance):
        self.user.refresh_from_db()
        self.conversation.refresh_from_db()
        self.assertEqual(self.user.credits, balance)
        self.assertIsNone(self.conversation.responding_at)

    def test_preparation_failure_rolls_back_question_credits_and_claim(self):
        with patch("chat.responding.services.chat_messages", side_effect=RuntimeError("context failed")):
            with self.assertRaisesRegex(RuntimeError, "context failed"):
                self.prepare()
        self.assert_released(100)
        self.assertFalse(self.conversation.messages.exists())
        self.assertEqual(self.conversation.title, "")
        self.assertFalse(CreditReservation.objects.exists())

    def test_unexpected_recorder_error_rolls_back_everything_before_handover(self):
        with patch("chat.responding.start_call", side_effect=RuntimeError("recorder")):
            with self.assertRaisesRegex(RuntimeError, "recorder"):
                self.prepare()
        self.assert_released(100)
        self.assertFalse(self.conversation.messages.exists())
        self.assertFalse(CreditReservation.objects.exists())

    def test_abandoned_stream_recovery_only_removes_its_question_and_cannot_charge_later(self):
        prior = self.conversation.messages.create(role=Message.Role.USER, content="前文")
        with patch("chat.responding.llm.stream_chat", return_value=iter(["暫存片段"])):
            reply = self.prepare()
            next(reply)
            hold = CreditReservation.objects.get()
            self.assertEqual(hold.target_id, self.conversation.messages.last().pk)
            with patch("chat.responding.timezone.now", return_value=hold.expires_at + timezone.timedelta(seconds=1)):
                self.assertEqual(recover_expired(), (1, 10))
                self.assertEqual(recover_expired(), (0, 0))
                self.conversation.refresh_from_db()
                self.assertIsNone(self.conversation.responding_at)
                body = "".join(reply)
            reply.close()
        self.assertIn('"restore": "hello"', body)
        self.assertIn('"balance": 100', body)
        self.assertIn(site_text("gen.reservation_closed"), body)
        self.assert_released(100)
        self.assertEqual(self.conversation.messages.get(), prior)
        self.assertFalse(self.user.transactions.exists())
        hold.refresh_from_db()
        self.assertEqual(hold.status, CreditReservation.Status.EXPIRED)

    def test_active_stream_extends_both_deadlines_then_settles_once(self):
        with patch("chat.responding.llm.stream_chat", return_value=iter(["第一段", "第二段"])):
            reply = self.prepare()
            hold = CreditReservation.objects.get()
            original_deadline = hold.expires_at
            next(reply)
            later = original_deadline - timezone.timedelta(seconds=10)
            with patch("chat.responding.timezone.now", return_value=later):
                next(reply)
            with patch("chat.responding.timezone.now", return_value=original_deadline + timezone.timedelta(seconds=1)):
                self.assertEqual(recover_expired(), (0, 0))
                with self.assertRaises(ReplyBusy):
                    self.prepare()
                reply.close()
                reply.close()
        hold.refresh_from_db()
        self.assertGreater(hold.expires_at, original_deadline)
        self.assertEqual((hold.status, hold.charged_credits), (CreditReservation.Status.SETTLED, 1))
        self.assert_released(99)
        self.assertEqual(self.user.transactions.get().delta, -1)

    def test_closing_unread_response_refunds_once_without_calling_provider(self):
        with patch("chat.responding.llm.stream_chat") as provider:
            response = event_stream_response(self.prepare())
            self.user.refresh_from_db()
            self.assertEqual(self.user.credits, 90)
            response.close()
            response.close()
            provider.assert_not_called()
        self.assert_released(100)
        self.assertFalse(self.conversation.messages.exists())
        self.assertFalse(self.user.transactions.exists())

    def test_partial_disconnect_persists_reply_and_charges_once(self):
        with patch("chat.responding.llm.stream_chat", return_value=iter(["一段回覆", "還沒送出"])):
            response = event_stream_response(self.prepare())
            self.assertIn("一段回覆", next(iter(response.streaming_content)).decode())
            response.close()
            response.close()
        self.assert_released(99)
        reply = self.conversation.messages.get(role=Message.Role.ASSISTANT)
        self.assertEqual(reply.content, "一段回覆")
        self.assertEqual(reply.charged_credits, 1)
        self.assertEqual(list(self.user.transactions.values_list("delta", flat=True)), [-1])

    def test_reply_storage_failure_refunds_and_restores_the_question(self):
        with patch("chat.responding.llm.stream_chat", return_value=iter(["無法保存的回覆"])):
            response = event_stream_response(self.prepare())
            with patch("chat.responding.Message.objects.create", side_effect=DatabaseError("storage")):
                with self.assertLogs("chat.responding", level="ERROR"):
                    body = b"".join(response.streaming_content).decode()
            response.close()
            response.close()
        self.assertIn('"restore": "hello"', body)
        self.assertNotIn('"done": true', body)
        self.assert_released(100)
        self.assertFalse(self.conversation.messages.exists())
        self.assertFalse(self.user.transactions.exists())
        record = AiCallLog.objects.get(purpose=AiCallLog.Purpose.CHAT)
        self.assertEqual((record.status, record.charged_credits), (AiCallLog.Status.FAILED, 0))

    def test_reply_ledger_failure_rolls_back_the_reply_and_refunds(self):
        with patch("chat.responding.llm.stream_chat", return_value=iter(["帳本存不下的回覆"])):
            response = event_stream_response(self.prepare())
            with patch("accounts.billing.CreditTransaction.objects.create", side_effect=DatabaseError("ledger")):
                with self.assertLogs("chat.responding", level="ERROR"):
                    body = b"".join(response.streaming_content).decode()
            response.close()
        self.assertIn('"restore": "hello"', body)
        self.assert_released(100)
        self.assertFalse(self.conversation.messages.exists())
        self.assertFalse(self.user.transactions.exists())
        self.assertEqual(AiCallLog.objects.get().charged_credits, 0)

    def test_disconnect_storage_failure_refunds_once_without_yielding(self):
        with patch("chat.responding.llm.stream_chat", return_value=iter(["已交付的回覆", "後續內容"])):
            response = event_stream_response(self.prepare())
            next(iter(response.streaming_content))
            with patch("chat.responding.Message.objects.create", side_effect=DatabaseError("storage")):
                with self.assertLogs("chat.responding", level="ERROR"):
                    response.close()
                    response.close()
        self.assert_released(100)
        self.assertFalse(self.conversation.messages.exists())
        self.assertFalse(self.user.transactions.exists())
        record = AiCallLog.objects.get()
        self.assertEqual((record.status, record.charged_credits), (AiCallLog.Status.DISCONNECTED, 0))

    def test_disconnect_closes_upstream_even_while_its_reference_is_retained(self):
        closed = []

        def upstream():
            try:
                yield "已經收到"
                yield "尚未送出"
            finally:
                closed.append(True)

        # 刻意保留參照：不能讓 generator 的 GC 掩蓋漏掉 close 的實作。
        stream = upstream()
        with patch("chat.responding.llm.stream_chat", return_value=stream):
            response = event_stream_response(self.prepare())
            next(iter(response.streaming_content))
            response.close()
            response.close()
        self.assertEqual(closed, [True])
        self.assert_released(99)

    def test_upstream_close_failure_preserves_the_original_model_error(self):
        class FailedStream:
            def __iter__(self):
                return self

            def __next__(self):
                raise LlmError("原始模型錯誤")

            def close(self):
                raise RuntimeError("資源清理錯誤")

        with patch("chat.responding.llm.stream_chat", return_value=FailedStream()):
            response = event_stream_response(self.prepare())
            with self.assertLogs("chat.responding", level="ERROR") as logged:
                body = b"".join(response.streaming_content).decode()
            response.close()
        self.assertIn("原始模型錯誤", body)
        self.assertNotIn("資源清理錯誤", body)
        self.assertIn("Unable to close upstream chat stream", logged.output[0])
        self.assert_released(100)
        self.assertFalse(self.conversation.messages.exists())

    def test_close_failure_does_not_interrupt_disconnect_settlement(self):
        def upstream():
            try:
                yield "已經收到"
                yield "尚未送出"
            finally:
                raise RuntimeError("close failed")

        stream = upstream()
        with patch("chat.responding.llm.stream_chat", return_value=stream):
            response = event_stream_response(self.prepare())
            next(iter(response.streaming_content))
            with self.assertLogs("chat.responding", level="ERROR"):
                response.close()
        self.assert_released(99)
        self.assertEqual(list(self.user.transactions.values_list("delta", flat=True)), [-1])
        self.assertEqual(
            self.conversation.messages.get(role=Message.Role.ASSISTANT).content,
            "已經收到",
        )

    def test_insufficient_balance_rolls_back_claim(self):
        self.user.credits = 0
        self.user.save(update_fields=["credits"])
        with self.assertRaises(InsufficientCredits):
            self.prepare()
        self.assert_released(0)
        self.assertFalse(self.conversation.messages.exists())

    def test_busy_conversation_keeps_original_claim_and_balance(self):
        Conversation.claim_response(self.conversation.pk)
        self.conversation.refresh_from_db()
        claim = self.conversation.responding_at
        with self.assertRaises(ReplyBusy):
            self.prepare()
        self.user.refresh_from_db()
        self.conversation.refresh_from_db()
        self.assertEqual(self.user.credits, 100)
        self.assertEqual(self.conversation.responding_at, claim)

    def test_partial_failure_audit_matches_reply_and_member_charge(self):
        for exception in (LlmError("模型中途失敗"), RuntimeError("串流中途失敗")):
            with self.subTest(error=type(exception).__name__):
                self.conversation.messages.all().delete()
                self.user.transactions.all().delete()
                AiCallLog.objects.all().delete()
                self.user.credits = 100
                self.user.save(update_fields=["credits"])

                def upstream(model_id, messages, config, record=None):
                    record.append_delta("已交付的有效片段")
                    yield "已交付的有效片段"
                    raise exception

                with patch("chat.responding.llm.stream_chat", side_effect=upstream):
                    response = event_stream_response(self.prepare())
                    body = b"".join(response.streaming_content).decode()
                    response.close()
                self.assertIn("已交付的有效片段", body)
                self.assert_released(99)
                log = AiCallLog.objects.get(purpose=AiCallLog.Purpose.CHAT)
                reply = self.conversation.messages.get(role=Message.Role.ASSISTANT)
                charge = self.user.transactions.get()
                self.assertEqual(log.actor_id, self.user.pk)
                self.assertEqual(log.status, AiCallLog.Status.FAILED)
                self.assertEqual(log.error_type, type(exception).__name__)
                self.assertEqual(log.response_text, "已交付的有效片段")
                self.assertEqual(log.charged_credits, reply.charged_credits)
                self.assertEqual(log.charged_credits, -charge.delta)
                self.assertEqual(log.charged_credits, 1)

    def test_partial_failure_with_audit_disabled_still_charges_member_once(self):
        self.config.ai_log_enabled = False
        self.config.save()
        cache.clear()

        def upstream(model_id, messages, config, record=None):
            record.append_delta("有效片段")
            yield "有效片段"
            raise LlmError("模型中斷")

        with patch("chat.responding.llm.stream_chat", side_effect=upstream):
            response = event_stream_response(self.prepare())
            b"".join(response.streaming_content)
            response.close()
        self.assert_released(99)
        self.assertEqual(self.user.transactions.get().delta, -1)
        self.assertFalse(AiCallLog.objects.exists())

    def test_expired_unread_reply_cannot_release_a_newer_claim(self):
        old_reply = self.prepare()
        later = old_reply.claimed_at + timezone.timedelta(seconds=RESPONSE_CLAIM_TIMEOUT + 1)
        with patch("chat.responding.timezone.now", return_value=later):
            new_reply = self.prepare()
            old_reply.close()
            old_reply.close()
            self.user.refresh_from_db()
            self.conversation.refresh_from_db()
            self.assertEqual(self.user.credits, 90)
            self.assertEqual(self.conversation.responding_at, new_reply.claimed_at)
            with self.assertRaises(ReplyBusy):
                self.prepare()
            new_reply.close()
        self.assert_released(100)
        self.assertFalse(self.conversation.messages.exists())
        self.assertFalse(self.user.transactions.exists())

    def test_expired_partial_reply_settles_its_cost_without_releasing_newer_claim(self):
        with patch("chat.responding.llm.stream_chat", return_value=iter(["已交付片段", "後續內容"])):
            old_reply = self.prepare()
            next(old_reply)
            later = old_reply.claimed_at + timezone.timedelta(seconds=RESPONSE_CLAIM_TIMEOUT + 1)
            with patch("chat.responding.timezone.now", return_value=later):
                new_reply = self.prepare()
                old_reply.close()
                self.user.refresh_from_db()
                self.conversation.refresh_from_db()
                self.assertEqual(self.user.credits, 89)
                self.assertEqual(self.conversation.responding_at, new_reply.claimed_at)
                with self.assertRaises(ReplyBusy):
                    self.prepare()
                new_reply.close()
        self.assert_released(99)
        self.assertEqual(self.user.transactions.get().delta, -1)
        self.assertEqual(self.conversation.messages.get(role=Message.Role.ASSISTANT).content, "已交付片段")

    def test_claim_response_keeps_boolean_contract_and_optional_release_is_compare_and_swap(self):
        first = timezone.now()
        self.assertIs(Conversation.claim_response(self.conversation.pk, claimed_at=first), True)
        Conversation.release_response(self.conversation.pk, expected_timestamp=first - timezone.timedelta(seconds=1))
        self.conversation.refresh_from_db()
        self.assertEqual(self.conversation.responding_at, first)
        self.assertIs(Conversation.claim_response(self.conversation.pk), False)
        Conversation.release_response(self.conversation.pk, expected_timestamp=first)
        self.conversation.refresh_from_db()
        self.assertIsNone(self.conversation.responding_at)
