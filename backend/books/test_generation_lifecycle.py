"""串流回應的關閉責任：尚未開始與已交付片段都必須正確釋放資源。"""
import json
from datetime import timedelta
from unittest.mock import MagicMock, patch

from django.core.cache import cache
from django.db import DatabaseError
from django.test import RequestFactory, TestCase
from django.utils import timezone

from accounts.models import CreditReservation, CreditTransaction, User
from accounts.reservations import recover_expired
from audit.models import ActivityLog, AiCallLog
from books import services
from books.api import generations
from books.models import Book, Chapter, Character, LlmModel
from books.revisions import RevisionStorageError
from books.utils import count_chars
from core.models import SiteConfiguration
from core.testing import keep_database_connection


class GenerationResponseLifecycleTests(TestCase):
    def setUp(self):
        self.enterContext(keep_database_connection())
        cache.clear()
        self.addCleanup(cache.clear)
        config = SiteConfiguration.get()
        config.openrouter_api_key = "test-key"
        config.ai_log_enabled = True
        config.save()
        self.user = User.objects.create_user(birth_date="1990-01-01", username="stream-lifecycle", credits=1000)
        self.model = LlmModel.objects.create(
            name="目前模型", vendor="Test", openrouter_id="test/new", rate_per_kchars=10,
        )
        self.previous_model = LlmModel.objects.create(
            name="原稿模型", vendor="Test", openrouter_id="test/old", rate_per_kchars=10,
        )
        self.book = Book.objects.create(owner=self.user, title="串流測試", default_model=self.model)
        self.chapter = Chapter.objects.create(
            book=self.book, order=1, title="原章名", content="原稿", word_count=2,
            status=Chapter.Status.DONE, model_used=self.previous_model,
        )

    def response(self):
        request = RequestFactory().post("/api/generate/", data="{}", content_type="application/json")
        request.user = self.user
        return generations(request, self.book.pk, self.chapter.pk)

    def test_closing_an_unconsumed_response_restores_the_original_chapter_once(self):
        with patch("books.services.stream_chat") as provider:
            response = self.response()
            self.chapter.refresh_from_db()
            self.assertEqual(self.chapter.status, Chapter.Status.GENERATING)
            self.user.refresh_from_db()
            self.assertLess(self.user.credits, 1000)
            response.close()
            response.close()

        provider.assert_not_called()
        self.chapter.refresh_from_db()
        self.user.refresh_from_db()
        self.assertEqual(self.chapter.status, Chapter.Status.DONE)
        self.assertEqual(self.chapter.content, "原稿")
        self.assertEqual(self.chapter.word_count, 2)
        self.assertEqual(self.chapter.model_used_id, self.previous_model.pk)
        self.assertEqual(self.user.credits, 1000)
        self.assertFalse(self.user.transactions.exists())
        record = AiCallLog.objects.get()
        self.assertEqual(record.status, AiCallLog.Status.DISCONNECTED)
        self.assertEqual(record.charged_credits, 0)
        self.assertEqual(ActivityLog.objects.filter(action="ai.chapter_generation_disconnected").count(), 1)

    def test_disconnect_closes_the_retained_upstream_and_bills_only_delivered_text(self):
        closed = []

        def stream():
            try:
                yield "已送到畫面的片段"
                yield "不應送出的尾段"
            finally:
                closed.append(True)

        upstream = stream()  # 保留參照，防止 GC 意外代替應用層完成 close。
        with patch("books.services.stream_chat", return_value=upstream):
            response = self.response()
            first = next(iter(response.streaming_content)).decode()
            self.assertEqual(json.loads(first.removeprefix("data: ")), {"delta": "已送到畫面的片段"})
            response.close()
            response.close()

        self.assertEqual(closed, [True])
        self.user.refresh_from_db()
        self.chapter.refresh_from_db()
        cost = self.model.cost_for_chars(count_chars("已送到畫面的片段"))
        self.assertEqual(self.user.credits, 1000 - cost)
        self.assertEqual(list(self.user.transactions.values_list("delta", flat=True)), [-cost])
        self.assertEqual(self.chapter.status, Chapter.Status.DONE)
        self.assertEqual(self.chapter.content, "原稿")
        self.assertEqual(self.chapter.model_used_id, self.previous_model.pk)

    def test_completed_stream_accepts_iterators_without_close_and_does_not_refund_on_close(self):
        with patch("books.services.stream_chat", return_value=iter(["完成的新正文"])):
            response = self.response()
            events = [json.loads(part.decode().removeprefix("data: ")) for part in response.streaming_content]
            response.close()
            response.close()
        self.assertTrue(events[-1]["done"])
        self.user.refresh_from_db()
        self.chapter.refresh_from_db()
        self.assertEqual(self.user.credits, 1000 - events[-1]["cost"])
        self.assertEqual(self.chapter.content, "完成的新正文")
        self.assertEqual(self.user.transactions.count(), 1)

    def test_upstream_close_failure_does_not_skip_disconnect_settlement(self):
        upstream = MagicMock()
        upstream.__iter__.return_value = iter(["已交付片段", "尚未交付"])
        upstream.close.side_effect = RuntimeError("close failed")
        with patch("books.services.stream_chat", return_value=upstream):
            response = self.response()
            next(iter(response.streaming_content))
            with self.assertLogs("books.application.generation", level="ERROR"):
                response.close()
        upstream.close.assert_called_once()
        self.user.refresh_from_db()
        self.chapter.refresh_from_db()
        cost = self.model.cost_for_chars(count_chars("已交付片段"))
        self.assertEqual(self.user.credits, 1000 - cost)
        self.assertEqual(list(self.user.transactions.values_list("delta", flat=True)), [-cost])
        self.assertEqual(self.chapter.content, "原稿")
        self.assertEqual(self.chapter.status, Chapter.Status.DONE)
        self.assertEqual(AiCallLog.objects.get().status, AiCallLog.Status.DISCONNECTED)

    @staticmethod
    def events(response):
        return [json.loads(part.decode().removeprefix("data: ")) for part in response.streaming_content]

    def test_deleting_the_original_model_during_a_failed_rewrite_still_restores_the_chapter(self):
        """後台在重寫途中刪掉原稿用的模型：還原不得寫入已刪除的列，原稿與預扣都要收乾淨。"""
        def stream(*args, **kwargs):
            yield "新稿的已交付片段。"
            LlmModel.objects.filter(pk=self.previous_model.pk).delete()
            raise services.LlmError("模型中斷")

        with patch("books.services.stream_chat", side_effect=stream):
            last = self.events(self.response())[-1]

        self.assertIn("error", last)
        self.chapter.refresh_from_db()
        self.user.refresh_from_db()
        self.assertEqual(self.chapter.status, Chapter.Status.DONE)
        self.assertEqual(self.chapter.content, "原稿")
        self.assertEqual(self.chapter.generation_token, "")
        self.assertIsNone(self.chapter.model_used_id)  # 原本的出處已不存在，退回未記錄
        self.assertEqual(self.user.credits, 999)  # 只收已交付的那一小段，預扣其餘退還
        self.assertEqual(list(self.user.transactions.values_list("delta", flat=True)), [-1])

    # 只驗單次模型呼叫；mock 回應很短，關掉未達字數續寫（另見 books.test_generation_continuation）。
    @patch("books.application.generation.writing.CONTINUATION_MAX_ROUNDS", 0)
    def test_deleting_the_claimed_model_mid_stream_keeps_the_new_text_and_its_billing(self):
        """生成途中模型被刪：新正文照存、照收費，只是章節不再記錄出自哪個模型。"""
        text = "新的完整正文。"

        def stream(*args, **kwargs):
            yield text
            LlmModel.objects.filter(pk=self.model.pk).delete()

        with patch("books.services.stream_chat", side_effect=stream):
            events = self.events(self.response())

        self.assertTrue(events[-1]["done"])
        self.chapter.refresh_from_db()
        self.user.refresh_from_db()
        cost = self.model.cost_for_chars(count_chars(text))
        self.assertEqual(self.chapter.status, Chapter.Status.DONE)
        self.assertEqual(self.chapter.content, text)
        self.assertIsNone(self.chapter.model_used_id)
        self.assertEqual(self.user.credits, 1000 - cost)
        ledger = self.user.transactions.get()
        self.assertEqual((ledger.delta, ledger.model_name), (-cost, "目前模型"))
        self.assertEqual(AiCallLog.objects.get().model_name, "目前模型")  # 稽核留的是名稱快照

    def test_partial_text_stays_a_paid_draft_when_the_claimed_model_is_deleted(self):
        """草稿重寫失敗而留下片段時，片段與收費要一致：不能收了錢卻因外鍵錯誤丟掉片段。"""
        Chapter.objects.filter(pk=self.chapter.pk).update(
            status=Chapter.Status.DRAFT, content="", word_count=0, model_used=None,
        )

        def stream(*args, **kwargs):
            yield "已交付片段"
            LlmModel.objects.filter(pk=self.model.pk).delete()
            raise services.LlmError("模型中斷")

        with patch("books.services.stream_chat", side_effect=stream):
            last = self.events(self.response())[-1]

        self.assertIn("error", last)
        self.chapter.refresh_from_db()
        self.user.refresh_from_db()
        self.assertEqual(self.chapter.status, Chapter.Status.DRAFT)
        self.assertEqual(self.chapter.content, "已交付片段")
        self.assertIsNone(self.chapter.model_used_id)
        self.assertEqual(self.user.credits, 999)

    def test_partial_revision_failure_keeps_original_draft_and_refunds(self):
        Chapter.objects.filter(pk=self.chapter.pk).update(status=Chapter.Status.DRAFT)

        def stream(*args, **kwargs):
            yield "無法保存的片段"
            raise services.LlmError("模型中斷")

        with patch("books.services.stream_chat", side_effect=stream):
            response = self.response()
            with patch("books.revisions.save_revision", side_effect=RevisionStorageError):
                with self.assertLogs("books.application.generation", level="ERROR"):
                    last = self.events(response)[-1]
            response.close()
            response.close()
        self.assertIn("error", last)
        self.assertEqual((last["cost"], last["balance"]), (0, 1000))
        self.chapter.refresh_from_db()
        self.user.refresh_from_db()
        self.assertEqual((self.chapter.status, self.chapter.content, self.chapter.generation_token),
                         (Chapter.Status.DRAFT, "原稿", ""))
        self.assertEqual(self.user.credits, 1000)
        self.assertFalse(self.user.transactions.exists())
        self.assertFalse(self.chapter.revisions.filter(content="無法保存的片段").exists())
        record = AiCallLog.objects.get()
        self.assertEqual((record.status, record.charged_credits), (AiCallLog.Status.FAILED, 0))

    def test_disconnected_partial_revision_failure_refunds_once(self):
        Chapter.objects.filter(pk=self.chapter.pk).update(status=Chapter.Status.DRAFT)
        with patch("books.services.stream_chat", return_value=iter(["無法保存的片段", "後續內容"])):
            response = self.response()
            next(iter(response.streaming_content))
            with patch("books.revisions.save_revision", side_effect=RevisionStorageError):
                with self.assertLogs("books.application.generation", level="ERROR"):
                    response.close()
                    response.close()
        self.chapter.refresh_from_db()
        self.user.refresh_from_db()
        self.assertEqual((self.chapter.status, self.chapter.content, self.chapter.generation_token),
                         (Chapter.Status.DRAFT, "原稿", ""))
        self.assertEqual(self.user.credits, 1000)
        self.assertFalse(self.user.transactions.exists())
        record = AiCallLog.objects.get()
        self.assertEqual((record.status, record.charged_credits), (AiCallLog.Status.DISCONNECTED, 0))

    def test_closing_an_unconsumed_response_after_the_original_model_was_deleted_refunds_once(self):
        with patch("books.services.stream_chat") as provider:
            response = self.response()
            LlmModel.objects.filter(pk=self.previous_model.pk).delete()
            response.close()
            response.close()

        provider.assert_not_called()
        self.chapter.refresh_from_db()
        self.user.refresh_from_db()
        self.assertEqual(self.chapter.status, Chapter.Status.DONE)
        self.assertEqual(self.chapter.content, "原稿")
        self.assertEqual(self.chapter.generation_token, "")
        self.assertIsNone(self.chapter.model_used_id)
        self.assertEqual(self.user.credits, 1000)
        self.assertFalse(self.user.transactions.exists())

    def expire_pending(self):
        CreditReservation.objects.filter(status="pending").update(expires_at=timezone.now() - timedelta(seconds=1))
        return recover_expired()

    def test_expired_rewrite_restores_original_even_without_a_stream_finalizer(self):
        Book.objects.update(auto_recap=True)
        Character.objects.create(book=self.book, name="林夏")
        response = self.response()
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.model_used_id, self.previous_model.pk)
        held = 1000 - self.user.credits
        self.assertEqual(self.expire_pending(), (3, held))
        self.chapter.refresh_from_db()
        self.assertEqual((self.chapter.status, self.chapter.generation_token, self.chapter.content),
                         (Chapter.Status.DONE, "", "原稿"))
        self.assertEqual(self.chapter.model_used_id, self.previous_model.pk)
        self.assertEqual(CreditReservation.objects.filter(status="expired").count(), 3)
        response.close()
        self.assertEqual(recover_expired(), (0, 0))
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 1000)
        self.assertFalse(self.user.transactions.exists())

    def test_recovered_stream_stops_sending_deltas_and_cannot_release_a_new_claim(self):
        with patch("books.services.stream_chat", return_value=iter(["前段", "遲到的尾段"])), patch(
            "books.application.generation.claim.CLAIM_REFRESH", timedelta(0),
        ):
            response = self.response()
            parts = iter(response.streaming_content)
            next(parts)
            self.assertEqual(self.expire_pending()[0], 1)
            Chapter.objects.filter(pk=self.chapter.pk).update(status="generating", generation_token="next")
            events = [json.loads(part.decode().removeprefix("data: ")) for part in parts]
            self.assertEqual(len(events), 1)
            self.assertIn("error", events[0])
            self.assertEqual((events[0]["cost"], events[0]["balance"]), (0, 1000))
            response.close()
        self.chapter.refresh_from_db()
        self.assertEqual((self.chapter.generation_token, self.chapter.content), ("next", "原稿"))
        self.assertFalse(self.user.transactions.exists())

    def test_sweeper_only_refunds_unfinished_steps_after_chapter_commit(self):
        Book.objects.update(auto_recap=True)
        Character.objects.create(book=self.book, name="林夏")
        with patch("books.services.stream_chat", return_value=iter(["新的正文"])), patch(
            "books.services.complete_chat",
        ) as complete:
            response = self.response()
            parts = iter(response.streaming_content)
            next(parts)
            self.assertIn("ai_notes_updating", next(parts).decode())
            self.assertEqual(self.expire_pending()[0], 2)
            done = [json.loads(part.decode().removeprefix("data: ")) for part in parts][-1]
            self.assertEqual((done["cost"], done["balance"]), (1, 999))
            self.assertTrue(done["ai_notes_warning"] and done["recap_warning"])
            complete.assert_not_called()
            response.close()
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.content, "新的正文")
        self.assertEqual(list(self.user.transactions.values_list("delta", flat=True)), [-1])
        self.assertEqual(CreditReservation.objects.get(status="settled").purpose, "chapter")

    def test_chapter_heartbeat_extends_postprocessing_holds(self):
        Book.objects.update(auto_recap=True)
        with patch("books.services.stream_chat", return_value=iter(["首句"])), patch(
            "books.application.generation.claim.CLAIM_REFRESH", timedelta(0),
        ):
            response = self.response()
            CreditReservation.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
            next(iter(response.streaming_content))
            self.assertEqual(recover_expired(), (0, 0))
            self.assertEqual(CreditReservation.objects.filter(status="pending").count(), 2)
            response.close()

    def test_interrupt_with_ledger_write_error_rolls_back_partial_and_refunds_now(self):
        with patch("books.services.stream_chat", return_value=iter(["前段", "尾段"])):
            response = self.response()
            next(iter(response.streaming_content))
            with patch.object(CreditTransaction.objects, "create", side_effect=DatabaseError), self.assertLogs(
                "books.application.generation", level="ERROR",
            ):
                response.close()
        self.chapter.refresh_from_db()
        self.user.refresh_from_db()
        self.assertEqual((self.chapter.content, self.chapter.status, self.chapter.generation_token), ("原稿", "done", ""))
        self.assertEqual(self.user.credits, 1000)
        self.assertEqual(CreditReservation.objects.get().status, "refunded")

    def test_newer_chapter_edit_during_notes_discards_stale_results_and_skips_auto_recap(self):
        Book.objects.update(auto_recap=True)
        lead = Character.objects.create(book=self.book, name="林夏")

        def edit_before_reply(*args, **kwargs):
            Chapter.objects.filter(pk=self.chapter.pk).update(content="另一分頁的新稿")
            return json.dumps({"updates": [{"character_id": lead.pk, "note": "不符合新稿"}]})

        with patch("books.services.stream_chat", return_value=iter(["舊的正文"])), patch(
            "books.services.complete_chat", side_effect=edit_before_reply,
        ) as complete:
            response = self.response()
            done = [json.loads(part.decode().removeprefix("data: ")) for part in response.streaming_content][-1]
            response.close()
        complete.assert_called_once()
        lead.refresh_from_db()
        self.chapter.refresh_from_db()
        self.assertEqual((self.chapter.content, lead.ai_notes), ("另一分頁的新稿", ""))
        self.assertEqual((done["balance"], done["cost"]), (999, 1))
        self.assertEqual(CreditReservation.objects.filter(status="refunded").count(), 2)
