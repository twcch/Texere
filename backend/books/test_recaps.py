"""前情摘要：預扣結算、失敗退款、指紋衝突、脈絡注入、作者頁與生成後自動模式。"""
import json
from unittest.mock import patch

from django.core.cache import cache
from django.db import DatabaseError, connection
from django.test import RequestFactory, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.models import User
from audit.models import AiCallLog
from books import services
from books.api import generations
from books.llm.context import book_context
from books.models import Book, Chapter, Character, LlmModel
from books.recap_models import ChapterRecap, ContentFingerprint, content_fingerprint
from books.recaps import (
    RECAP_ESTIMATE_CHARS,
    RecapError,
    generate_recap,
    previous_state,
    recap_context,
)
from core import concurrency
from core.models import SiteConfiguration
from core.testing import keep_database_connection


def recap_json(summary="林夏收到來信，決定北上。", state="- 林夏：已出發北上\n- 來信人身分未明"):
    return json.dumps({"summary": summary, "state": state}, ensure_ascii=False)


class RecapServiceTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.config = SiteConfiguration.get()
        self.config.openrouter_api_key = "test-key"
        self.config.ai_log_enabled = True
        self.config.save()
        self.user = User.objects.create_user(username="recap-author", birth_date="1990-01-01", credits=1000)
        self.model = LlmModel.objects.create(name="摘要模型", vendor="Test", openrouter_id="test/recap", rate_per_kchars=10)
        self.book = Book.objects.create(owner=self.user, title="長篇", default_model=self.model)
        self.chapter = Chapter.objects.create(
            book=self.book, order=1, title="來信", content="林夏收到一封信。" * 20, word_count=160, status=Chapter.Status.DONE,
        )
        self.request = RequestFactory().post("/")
        self.request.user = self.user

    def generate(self, chapter=None):
        return generate_recap(
            request=self.request, user=self.user, book=self.book, chapter=chapter or self.chapter,
            model=self.model, config=self.config,
        )

    def test_generate_reserves_calls_the_model_and_settles_actual_cost(self):
        estimate = self.model.estimate_cost(RECAP_ESTIMATE_CHARS)

        def provider(*args, **kwargs):
            self.user.refresh_from_db()
            self.assertEqual(self.user.credits, 1000 - estimate)
            return recap_json()

        with patch("books.services.complete_chat", side_effect=provider):
            recap = self.generate()
        self.assertEqual(recap.summary, "林夏收到來信，決定北上。")
        self.assertEqual(recap.state, "- 林夏：已出發北上\n- 來信人身分未明")
        self.assertEqual(recap.source_fingerprint, content_fingerprint(self.chapter.content))
        self.assertEqual(recap.model_used, self.model)
        self.assertEqual(recap.charged_credits, 1)
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 999)
        self.assertEqual(list(self.user.transactions.values_list("delta", flat=True)), [-1])
        log = AiCallLog.objects.get()
        self.assertEqual((log.purpose, log.status, log.charged_credits), ("chapter_recap", "succeeded", 1))

    def test_second_tab_cannot_charge_for_a_recap_already_in_progress(self):
        def reply(*args, **kwargs):
            with self.assertRaises(RecapError) as busy:
                self.generate()
            self.assertEqual(busy.exception.code, "busy")
            self.assertEqual(self.user.credit_reservations.count(), 1)
            return recap_json()

        with patch("books.services.complete_chat", side_effect=reply) as provider:
            self.generate()
        provider.assert_called_once()
        self.assertEqual(self.user.credits, 999)
        self.assertEqual(list(self.user.transactions.values_list("delta", flat=True)), [-1])

    def test_model_failure_refunds_and_keeps_the_previous_recap(self):
        ChapterRecap.objects.create(chapter=self.chapter, summary="舊摘要", state="- 舊狀態", source_fingerprint="x")
        with patch("books.services.complete_chat", side_effect=services.LlmError("boom", text_key="errors.llm_connection")):
            with self.assertRaises(RecapError) as failure:
                self.generate()
        self.assertEqual(failure.exception.code, "llm_error")
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 1000)
        self.assertFalse(self.user.transactions.exists())
        self.assertEqual(ChapterRecap.objects.get(chapter=self.chapter).summary, "舊摘要")
        self.assertEqual(AiCallLog.objects.get().charged_credits, 0)

    def test_reservation_balance_read_failure_rolls_back_before_calling_the_model(self):
        with patch.object(User, "refresh_from_db", side_effect=DatabaseError("balance read failed")), patch(
            "books.services.complete_chat",
        ) as provider, self.assertRaises(DatabaseError):
            self.generate()
        provider.assert_not_called()
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 1000)
        self.assertFalse(self.user.transactions.exists())
        self.assertFalse(ChapterRecap.objects.exists())
        self.assertFalse(AiCallLog.objects.exists())

    def test_content_edited_during_the_call_is_not_summarised_and_is_refunded(self):
        def provider(*args, **kwargs):
            Chapter.objects.filter(pk=self.chapter.pk).update(content="作者同時改了正文")
            return recap_json()

        with patch("books.services.complete_chat", side_effect=provider):
            with self.assertRaises(RecapError) as failure:
                self.generate()
        self.assertEqual(failure.exception.code, "recap_conflict")
        self.assertFalse(ChapterRecap.objects.exists())
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 1000)

    def test_unfinished_or_empty_chapters_cannot_be_summarised(self):
        draft = Chapter.objects.create(book=self.book, order=2, title="草稿", content="", status=Chapter.Status.DRAFT)
        with patch("books.services.complete_chat") as provider:
            with self.assertRaises(RecapError) as failure:
                self.generate(draft)
            provider.assert_not_called()
        self.assertEqual(failure.exception.code, "recap_unavailable")

    def test_book_context_lists_previous_recaps_in_order_and_the_latest_state_within_budget(self):
        chapters = [self.chapter]
        for order in (2, 3):
            chapters.append(Chapter.objects.create(
                book=self.book, order=order, title=f"第{order}章名", content="正文" * 50, word_count=100, status=Chapter.Status.DONE,
            ))
        for index, chapter in enumerate(chapters, start=1):
            ChapterRecap.objects.create(chapter=chapter, summary=f"摘要{index}", state=f"- 狀態{index}",
                                        source_fingerprint=content_fingerprint(chapter.content))
        target = Chapter.objects.create(book=self.book, order=4, title="新章", status=Chapter.Status.DRAFT)
        context = book_context(self.book, target)
        self.assertLess(context.index("摘要1"), context.index("摘要2"))
        self.assertLess(context.index("摘要2"), context.index("摘要3"))
        self.assertIn("- 狀態3", context)
        self.assertNotIn("- 狀態1", context)
        self.assertIn("第三章", context.split("目前故事狀態")[1])
        # 之後章節的摘要不會洩漏到前面章節的脈絡裡。
        self.assertNotIn("摘要3", book_context(self.book, chapters[2]))
        # 預算不足時先放棄最舊的摘要，最新的一定保留。
        ChapterRecap.objects.filter(chapter=chapters[0]).update(summary="古" * 6_100)
        budgeted = recap_context(self.book, target)
        self.assertIn("摘要3", budgeted)
        self.assertNotIn("古古古", budgeted)

    def test_same_length_edits_exclude_stale_recaps_from_summary_and_state(self):
        ChapterRecap.objects.create(
            chapter=self.chapter, summary="舊情節", state="舊狀態",
            source_fingerprint=content_fingerprint(self.chapter.content),
        )
        target = Chapter.objects.create(book=self.book, order=2)
        Chapter.objects.filter(pk=self.chapter.pk).update(content=self.chapter.content.replace("林夏", "陳冬"))
        with CaptureQueriesContext(connection) as queries:
            self.assertEqual(recap_context(self.book, target), "")
            self.assertEqual(previous_state(self.book, target), "")
        for query in queries:
            # 正文只供 WHERE 中的指紋比對，不載入 Python。
            self.assertNotIn('"books_chapter"."content"', query["sql"].split(" FROM ", 1)[0])

    def test_previous_state_uses_the_latest_current_completed_chapter(self):
        ChapterRecap.objects.create(
            chapter=self.chapter, summary="有效摘要", state="有效狀態",
            source_fingerprint=content_fingerprint(self.chapter.content),
        )
        draft = Chapter.objects.create(book=self.book, order=2, content="未完成", status=Chapter.Status.DRAFT)
        ChapterRecap.objects.create(chapter=draft, summary="草稿摘要", state="草稿狀態",
                                    source_fingerprint=content_fingerprint(draft.content))
        target = Chapter.objects.create(book=self.book, order=3)
        self.assertEqual(previous_state(self.book, target), "有效狀態")

    def test_context_stops_loading_recaps_when_the_character_budget_is_full(self):
        chapters = Chapter.objects.bulk_create([
            Chapter(book=self.book, order=order, title=f"章{order}", content="正文", status=Chapter.Status.DONE)
            for order in range(2, 27)
        ])
        ChapterRecap.objects.bulk_create([
            ChapterRecap(chapter=chapter, summary="摘要" * 700, source_fingerprint=content_fingerprint(chapter.content))
            for chapter in chapters
        ])
        target = Chapter.objects.create(book=self.book, order=27)
        with patch.object(ChapterRecap, "from_db", wraps=ChapterRecap.from_db) as loaded:
            context = recap_context(self.book, target)
        self.assertIn("第二十六章", context)
        self.assertNotIn("第二章", context)
        self.assertLess(loaded.call_count, len(chapters))

    def test_deleting_the_model_keeps_the_recap_with_its_name_snapshot(self):
        with patch("books.services.complete_chat", return_value=recap_json()):
            recap = self.generate()
        self.model.delete()
        recap.refresh_from_db()
        self.assertIsNone(recap.model_used)
        self.assertEqual(recap.model_name, "摘要模型")


class RecapPageTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        config = SiteConfiguration.get()
        config.openrouter_api_key = "test-key"
        config.save()
        self.user = User.objects.create_user(username="recap-page", birth_date="1990-01-01", credits=500)
        self.other = User.objects.create_user(username="recap-other", birth_date="1990-01-01")
        self.model = LlmModel.objects.create(name="模型", vendor="Test", openrouter_id="test/page", rate_per_kchars=10)
        self.book = Book.objects.create(owner=self.user, title="作者書", default_model=self.model)
        self.chapter = Chapter.objects.create(
            book=self.book, order=1, title="首章", content="首章正文" * 10, word_count=40, status=Chapter.Status.DONE,
        )
        self.url = reverse("books:book_recaps", args=[self.book.pk])
        self.generate_url = reverse("books:book_recap_generate", args=[self.book.pk, self.chapter.pk])
        self.client.force_login(self.user)

    def test_page_is_owner_only_and_lists_done_chapters_with_estimate(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "首章")
        self.assertContains(response, self.generate_url)
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertEqual(self.client.post(self.generate_url).status_code, 404)

    def test_generate_button_creates_recap_and_replaying_unchanged_content_skips_the_model(self):
        with patch("books.services.complete_chat", return_value=recap_json()) as provider:
            response = self.client.post(self.generate_url)
            self.assertEqual(response.status_code, 302)
            self.assertEqual(ChapterRecap.objects.get(chapter=self.chapter).summary, "林夏收到來信，決定北上。")
            self.client.post(self.generate_url)
            self.assertEqual(provider.call_count, 1)
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 499)
        page = self.client.get(self.url)
        self.assertContains(page, "林夏收到來信，決定北上。")

    def test_auto_toggle_only_changes_the_flag(self):
        response = self.client.post(reverse("books:book_recap_auto", args=[self.book.pk]), {"auto_recap": "on"})
        self.assertEqual(response.status_code, 302)
        self.book.refresh_from_db()
        self.assertTrue(self.book.auto_recap)
        self.client.post(reverse("books:book_recap_auto", args=[self.book.pk]), {})
        self.book.refresh_from_db()
        self.assertFalse(self.book.auto_recap)
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 500)

    def test_page_detects_same_word_count_edits_without_loading_manuscripts(self):
        ChapterRecap.objects.create(
            chapter=self.chapter, summary="摘要", source_word_count=self.chapter.word_count,
            source_fingerprint=content_fingerprint(self.chapter.content),
        )
        self.assertFalse(self.client.get(self.url).context["rows"][0]["stale"])
        Chapter.objects.filter(pk=self.chapter.pk).update(content=self.chapter.content.replace("首章", "次章"))
        with CaptureQueriesContext(connection) as queries:
            page = self.client.get(self.url)
        self.assertTrue(page.context["rows"][0]["stale"])
        for query in queries:
            # 正文只能當資料庫端指紋函式的參數，不能是被選取（載入 Python）的欄位。
            self.assertNotRegex(query["sql"], r'(SELECT|,) "books_chapter"\."content"(,| FROM)')

    def test_exhausted_slots_refuse_manual_recaps_without_charging_or_calling_the_model(self):
        slots = concurrency.GenerationSlots(global_limit=1, per_user_limit=1)
        slots.acquire(self.user.pk)
        with patch.object(concurrency, "slots", slots), patch("books.services.complete_chat") as provider:
            response = self.client.post(self.generate_url)
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response["Retry-After"], "15")
        self.assertTrue(response["Content-Type"].startswith("text/html"))
        self.assertContains(response, self.generate_url, status_code=429)
        provider.assert_not_called()
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 500)
        self.assertFalse(ChapterRecap.objects.exists())
        self.assertFalse(AiCallLog.objects.exists())

    def test_manual_recap_releases_its_slot_on_success_and_failure(self):
        slots = concurrency.GenerationSlots(global_limit=1, per_user_limit=1)
        for result in (recap_json(), services.LlmError("boom", text_key="errors.llm_connection")):
            with self.subTest(result=type(result).__name__):
                def provider(*args, **kwargs):
                    self.assertEqual(slots.active(self.user.pk), 1)
                    if isinstance(result, Exception):
                        raise result
                    return result

                with patch.object(concurrency, "slots", slots), patch("books.services.complete_chat", side_effect=provider):
                    response = self.client.post(self.generate_url, {"force": "1"})
                self.assertEqual(response.status_code, 302)
                self.assertEqual(slots.active(), 0)


class AutoRecapGenerationTests(TestCase):
    def setUp(self):
        self.enterContext(keep_database_connection())
        cache.clear()
        self.addCleanup(cache.clear)
        self.config = SiteConfiguration.get()
        self.config.openrouter_api_key = "test-key"
        self.config.default_chapter_chars = 2000
        self.config.save()
        self.user = User.objects.create_user(username="auto-recap", birth_date="1990-01-01", credits=1000)
        self.model = LlmModel.objects.create(name="模型", vendor="Test", openrouter_id="test/auto", rate_per_kchars=10)
        self.book = Book.objects.create(owner=self.user, title="自動摘要", default_model=self.model, auto_recap=True)
        self.chapter = Chapter.objects.create(book=self.book, order=1, title="首章")
        self.body_estimate = self.model.estimate_cost(2000)
        self.recap_estimate = self.model.estimate_cost(RECAP_ESTIMATE_CHARS)

    def response(self):
        request = RequestFactory().post("/api/generate/", data="{}", content_type="application/json")
        request.user = self.user
        return generations(request, self.book.pk, self.chapter.pk)

    @staticmethod
    def events(response):
        return [json.loads(part.decode().removeprefix("data: ")) for part in response.streaming_content]

    def test_recap_is_prereserved_with_the_body_and_reported_in_the_done_event(self):
        def body(*args, **kwargs):
            self.user.refresh_from_db()
            self.assertEqual(self.user.credits, 1000 - self.body_estimate - self.recap_estimate)
            return iter(["林夏收到來信。"])

        with patch("books.services.stream_chat", side_effect=body), patch("books.services.complete_chat", return_value=recap_json()):
            events = self.events(self.response())
        self.assertTrue(any(event.get("recap_updating") for event in events))
        done = events[-1]
        self.assertEqual((done["cost"], done["chapter_cost"], done["recap_cost"], done["recap_warning"]), (2, 1, 1, ""))
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 998)
        self.assertEqual(ChapterRecap.objects.get(chapter=self.chapter).summary, "林夏收到來信，決定北上。")

    def test_recap_failure_warns_refunds_its_reservation_and_keeps_the_chapter(self):
        with patch("books.services.stream_chat", return_value=iter(["林夏收到來信。"])), patch(
            "books.services.complete_chat", side_effect=services.LlmError("boom", text_key="errors.llm_connection"),
        ):
            done = self.events(self.response())[-1]
        self.assertEqual((done["cost"], done["recap_cost"]), (1, 0))
        self.assertTrue(done["recap_warning"])
        self.chapter.refresh_from_db()
        self.assertEqual((self.chapter.status, self.chapter.content), (Chapter.Status.DONE, "林夏收到來信。"))
        self.assertFalse(ChapterRecap.objects.exists())
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 999)

    def test_books_without_auto_recap_do_not_reserve_or_call_the_recap_model(self):
        Book.objects.filter(pk=self.book.pk).update(auto_recap=False)
        with patch("books.services.stream_chat", return_value=iter(["正文"])), patch("books.services.complete_chat") as provider:
            done = self.events(self.response())[-1]
            provider.assert_not_called()
        self.assertEqual(done["recap_cost"], 0)
        self.assertFalse(ChapterRecap.objects.exists())

    def test_disconnect_at_character_notes_refunds_unused_recap_once(self):
        character = Character.objects.create(book=self.book, role=Character.Role.LEAD, name="林夏")
        notes = json.dumps({"updates": [{"character_id": character.pk, "note": "已收到來信。"}]})
        slots = concurrency.GenerationSlots(global_limit=1, per_user_limit=1)
        for result, charged in ((notes, 2), (services.LlmError("模型失敗"), 1)):
            with self.subTest(result=type(result).__name__):
                before = User.objects.get(pk=self.user.pk).credits
                with patch.object(concurrency, "slots", slots), patch(
                    "books.services.stream_chat", return_value=iter(["林夏收到來信。"]),
                ), patch("books.services.complete_chat", side_effect=[result]) as provider:
                    response = self.response()
                    stream = iter(response.streaming_content)
                    next(stream)
                    updating = json.loads(next(stream).decode().removeprefix("data: "))
                    self.assertTrue(updating["ai_notes_updating"])
                    response.close()
                    response.close()
                provider.assert_called_once()
                self.user.refresh_from_db()
                self.chapter.refresh_from_db()
                character.refresh_from_db()
                self.assertEqual(self.user.credits, before - charged)
                self.assertEqual((self.chapter.status, self.chapter.content), (Chapter.Status.DONE, "林夏收到來信。"))
                self.assertIn("已收到來信。", character.ai_notes)
                self.assertFalse(ChapterRecap.objects.exists())
                self.assertEqual(slots.active(), 0)


class DatabaseFingerprintTests(TestCase):
    """資料庫端算出的正文指紋要與 content_fingerprint 相同，否則每份摘要都會被當成過期。"""

    def test_database_side_fingerprint_is_the_sha256_of_the_utf8_text(self):
        owner = User.objects.create_user(username="fingerprint-author", birth_date="1990-01-01")
        book = Book.objects.create(owner=owner, title="指紋")
        expected = {
            "": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
            "plain ASCII": "9ee86342c12749433fa0d48dea6875e34a8daf520db162d4f5893a46e96dfff2",
            "第一章\u3000出航\n「你好嗎？」🚀": "e39d524b24888b4b51d7a600f2de47d6c826283b12601954bcdb775509cdde92",
        }
        for order, content in enumerate(expected, start=1):
            Chapter.objects.create(book=book, order=order, content=content)
        stored = dict(
            Chapter.objects.filter(book=book).annotate(fingerprint=ContentFingerprint("content"))
            .values_list("content", "fingerprint")
        )
        self.assertEqual(stored, expected)
