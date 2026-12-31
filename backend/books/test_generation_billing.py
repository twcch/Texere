"""正文與角色後處理均有作者付款，預扣、保存與斷線不得造成漏扣或重扣。"""
import json
from unittest.mock import patch

from django.core.cache import cache
from django.db import IntegrityError
from django.test import RequestFactory, TestCase

from accounts.models import User
from audit.models import AiCallLog
from books import services
from books.api import generations
from books.application.character_notes import CHARACTER_AI_NOTES_ESTIMATE_CHARS
from books.models import Book, Chapter, Character, LlmModel
from core.models import SiteConfiguration
from core.testing import keep_database_connection


class GenerationAndNotesBillingTests(TestCase):
    def setUp(self):
        self.enterContext(keep_database_connection())
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user(
            username="generation-and-notes-author", birth_date="1990-01-01", credits=500,
        )
        self.model = LlmModel.objects.create(
            name="計費檢查模型", vendor="Test", openrouter_id="test/billing", rate_per_kchars=10,
        )
        self.config = SiteConfiguration.get()
        self.config.openrouter_api_key = "test-key"
        self.config.default_chapter_chars = 3000
        self.config.ai_log_enabled = True
        self.config.save()
        self.book = Book.objects.create(owner=self.user, title="計費小說", default_model=self.model)
        self.chapter = Chapter.objects.create(book=self.book, order=1, title="來信")
        self.character = Character.objects.create(book=self.book, role=Character.Role.LEAD, name="林夏")
        self.body_estimate = self.model.estimate_cost(self.config.default_chapter_chars)
        self.notes_estimate = self.model.estimate_cost(CHARACTER_AI_NOTES_ESTIMATE_CHARS)
        self.total_estimate = self.body_estimate + self.notes_estimate

    def response(self):
        request = RequestFactory().post("/api/generate/", data="{}", content_type="application/json")
        request.user = self.user
        return generations(request, self.book.pk, self.chapter.pk)

    @staticmethod
    def events(response):
        return [json.loads(part.decode().removeprefix("data: ")) for part in response.streaming_content]

    # 只驗單次模型呼叫；mock 回應很短，關掉未達字數續寫（另見 books.test_generation_continuation）。
    @patch("books.application.generation.writing.CONTINUATION_MAX_ROUNDS", 0)
    def test_reserves_both_calls_before_generation_and_settles_to_the_same_author(self):
        def body(*args, **kwargs):
            self.user.refresh_from_db()
            self.assertEqual(self.user.credits, 500 - self.total_estimate)
            return iter(["林夏收到來信。"])

        def notes(*args, **kwargs):
            self.user.refresh_from_db()
            self.assertEqual(self.user.credits, 500 - 1 - self.notes_estimate)
            return json.dumps({"updates": [{"character_id": self.character.pk, "note": "已收到來信。"}]})

        with patch("books.services.stream_chat", side_effect=body), patch("books.services.complete_chat", side_effect=notes):
            events = self.events(self.response())
        done = events[-1]
        self.assertEqual((done["cost"], done["chapter_cost"], done["character_ai_notes_cost"]), (2, 1, 1))
        self.assertEqual(done["balance"], 498)
        self.assertEqual(list(self.user.transactions.values_list("delta", flat=True)), [-1, -1])
        self.assertEqual(set(AiCallLog.objects.values_list("actor_id", flat=True)), {self.user.pk})
        self.assertEqual(sorted(AiCallLog.objects.values_list("charged_credits", flat=True)), [1, 1])

    def test_balance_that_covers_only_the_body_never_starts_either_provider(self):
        self.user.credits = self.body_estimate
        self.user.save(update_fields=["credits"])
        with patch("books.services.stream_chat") as body, patch("books.services.complete_chat") as notes:
            response = self.response()
        self.assertEqual(response.status_code, 402)
        body.assert_not_called()
        notes.assert_not_called()
        self.user.refresh_from_db()
        self.chapter.refresh_from_db()
        self.assertEqual(self.user.credits, self.body_estimate)
        self.assertEqual(self.chapter.status, Chapter.Status.DRAFT)
        self.assertFalse(self.user.transactions.exists())

    def test_unstarted_response_refunds_both_reservations_only_once(self):
        with patch("books.services.stream_chat") as body, patch("books.services.complete_chat") as notes:
            response = self.response()
            response.close()
            response.close()
        body.assert_not_called()
        notes.assert_not_called()
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 500)
        self.assertFalse(self.user.transactions.exists())

    def test_disconnect_during_body_charges_partial_and_refunds_unused_notes(self):
        with patch("books.services.stream_chat", return_value=iter(["可讀片段", "尚未交付"])), patch("books.services.complete_chat") as notes:
            response = self.response()
            next(iter(response.streaming_content))
            response.close()
            response.close()
        notes.assert_not_called()
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 499)
        self.assertEqual(self.user.transactions.get().delta, -1)

    def test_disconnect_at_postprocessing_runs_and_charges_notes_once(self):
        with patch("books.services.stream_chat", return_value=iter(["本章完整正文。"])), patch("books.services.complete_chat", return_value='{"updates": []}') as notes:
            response = self.response()
            stream = iter(response.streaming_content)
            next(stream)
            updating = json.loads(next(stream).decode().removeprefix("data: "))
            self.assertTrue(updating["ai_notes_updating"])
            response.close()
            response.close()
        notes.assert_called_once()
        self.user.refresh_from_db()
        self.chapter.refresh_from_db()
        self.assertEqual(self.user.credits, 498)
        self.assertEqual(self.user.transactions.count(), 2)
        self.assertEqual(self.chapter.status, Chapter.Status.DONE)

    def test_model_failure_after_delivering_text_charges_that_partial_and_refunds_notes(self):
        for failure in (services.LlmError("模型中斷"), RuntimeError("串流異常")):
            with self.subTest(failure=type(failure).__name__):
                before = User.objects.get(pk=self.user.pk).credits

                def stream(*args, **kwargs):
                    yield "已交付給作者的片段。"
                    raise failure

                with patch("books.services.stream_chat", side_effect=stream), patch("books.services.complete_chat") as notes:
                    error = self.events(self.response())[-1]
                notes.assert_not_called()
                self.user.refresh_from_db()
                self.chapter.refresh_from_db()
                self.assertEqual(self.user.credits, before - 1)
                self.assertEqual(error["cost"], 1)
                self.assertEqual(error["balance"], self.user.credits)
                self.assertEqual(error["character_ai_notes_cost"], 0)
                self.assertEqual(self.chapter.content, "已交付給作者的片段。")
                record = AiCallLog.objects.order_by("-pk").first()
                self.assertEqual(record.status, AiCallLog.Status.FAILED)
                self.assertEqual(record.charged_credits, 1)

    def test_model_failure_before_delivering_text_refunds_everything(self):
        with patch("books.services.stream_chat", side_effect=services.LlmError("開始前失敗")), patch("books.services.complete_chat") as notes:
            error = self.events(self.response())[-1]
        notes.assert_not_called()
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 500)
        self.assertEqual(error["cost"], 0)
        self.assertEqual(error["balance"], 500)
        self.assertFalse(self.user.transactions.exists())

    def test_model_failure_during_rewrite_preserves_old_body_but_bills_new_delivered_text(self):
        Chapter.objects.filter(pk=self.chapter.pk).update(content="原完成稿。", word_count=5, status=Chapter.Status.DONE)

        def stream(*args, **kwargs):
            yield "新稿的已交付片段。"
            raise services.LlmError("模型中斷")

        with patch("books.services.stream_chat", side_effect=stream), patch("books.services.complete_chat") as notes:
            error = self.events(self.response())[-1]
        notes.assert_not_called()
        self.user.refresh_from_db()
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.content, "原完成稿。")
        self.assertEqual(self.chapter.status, Chapter.Status.DONE)
        self.assertEqual(self.user.credits, 499)
        self.assertEqual(error["cost"], 1)

    def test_failed_notes_refund_only_the_notes_and_keep_paid_body(self):
        with patch("books.services.stream_chat", return_value=iter(["完整正文。"])), patch("books.services.complete_chat", side_effect=services.LlmError("模型失敗")):
            done = self.events(self.response())[-1]
        self.assertEqual((done["cost"], done["chapter_cost"], done["character_ai_notes_cost"]), (1, 1, 0))
        self.assertTrue(done["ai_notes_warning"])
        self.user.refresh_from_db()
        self.chapter.refresh_from_db()
        self.assertEqual(self.user.credits, 499)
        self.assertEqual(self.user.transactions.count(), 1)
        self.assertEqual(self.chapter.content, "完整正文。")

    def test_main_ledger_failure_rolls_back_generated_body_and_never_calls_notes(self):
        Chapter.objects.filter(pk=self.chapter.pk).update(content="原稿。", word_count=3, status=Chapter.Status.DONE)
        with patch("books.services.stream_chat", return_value=iter(["新的正文。"])), patch("books.services.complete_chat") as notes, patch("accounts.billing.CreditTransaction.objects.create", side_effect=IntegrityError("ledger failed")):
            events = self.events(self.response())
        notes.assert_not_called()
        self.assertIn("error", events[-1])
        self.assertFalse(any(event.get("done") for event in events))
        self.user.refresh_from_db()
        self.chapter.refresh_from_db()
        self.assertEqual(self.user.credits, 500)
        self.assertEqual(self.chapter.content, "原稿。")
        self.assertEqual(self.chapter.status, Chapter.Status.DONE)
        self.assertFalse(self.user.transactions.exists())
        self.assertFalse(self.chapter.revisions.filter(content="新的正文。").exists())

    def test_book_without_injected_characters_only_reserves_and_charges_the_body(self):
        self.character.delete()
        with patch("books.services.stream_chat", return_value=iter(["正文。"])), patch("books.services.complete_chat") as notes:
            response = self.response()
            self.user.refresh_from_db()
            self.assertEqual(self.user.credits, 500 - self.body_estimate)
            done = self.events(response)[-1]
        notes.assert_not_called()
        self.assertEqual((done["cost"], done["chapter_cost"], done["character_ai_notes_cost"]), (1, 1, 0))

    def test_zero_rate_model_still_charges_one_credit_for_each_successful_call(self):
        self.model.rate_per_kchars = 0
        self.model.save(update_fields=["rate_per_kchars"])
        with patch("books.services.stream_chat", return_value=iter(["正文。"])), patch("books.services.complete_chat", return_value='{"updates": []}'):
            done = self.events(self.response())[-1]
        self.assertEqual(done["cost"], 2)
        self.assertEqual(done["balance"], 498)
