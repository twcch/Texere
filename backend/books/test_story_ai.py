"""長篇助手的預覽、資料邊界與收費合約。"""
import json
from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from audit.models import AiCallLog
from core.concurrency import SlotUnavailable
from core.models import SiteConfiguration

from . import services
from .llm.context import book_context
from .models import Book, Chapter, Character, Genre, LlmModel
from .recap_models import ChapterRecap, content_fingerprint
from .story_models import CharacterLink, StoryRun


class StoryAssistTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user(username="story-owner", birth_date="1990-02-01", credits=500)
        self.model = LlmModel.objects.create(name="模型", openrouter_id="test/fixture", rate_per_kchars=10)
        self.book = Book.objects.create(owner=self.user, title="候鳥", default_model=self.model, is_public=True)
        self.chapter = Chapter.objects.create(
            book=self.book, order=12, title="海上", status="done", content="🌊小青找到船票。", prompt="海中小島與船票",
        )
        self.config = SiteConfiguration.get()
        self.config.openrouter_api_key = "fixture"
        self.config.ai_log_enabled = True
        self.config.save()
        self.client.force_login(self.user)
        self.assist = reverse("api:story_assist", args=[self.book.pk, self.chapter.pk])
        self.preview = reverse("api:generation_preview", args=[self.book.pk, self.chapter.pk])
        self.edit = {"action": "edit", "mode": "polish", "text": "小青找到船票。", "offset": 1}

    def post(self, payload, url=None):
        return self.client.post(url or self.assist, payload, content_type="application/json")

    def quoted(self, data):
        response = self.post(data)
        self.assertEqual(response.status_code, 200, response.content)
        return {**data, "quote": response.json()["quote"]}

    def check_balance(self, cost):
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 500 - cost)
        self.assertEqual(list(self.user.transactions.values_list("delta", flat=True)), [-cost] if cost else [])

    def recap(self, order, summary, stale=False):
        chapter = self.book.chapters.create(order=order, title=f"往事 {order}", status="done", content=f"章節 {order}")
        ChapterRecap.objects.create(
            chapter=chapter, source_fingerprint=content_fingerprint("舊稿" if stale else chapter.content),
            summary=summary, state=f"狀態 {order}", source_word_count=4, model_name="測試",
        )
        return chapter

    def test_generation_preview_free_includes_real_sources_without_sending_or_exposing_samples(self):
        self.book.auto_recap = True
        self.book.save()
        self.config.openrouter_api_key = ""
        self.config.save()
        self.book.characters.create(name="小青")
        self.book.props.create(name="船票")
        self.book.style_samples.create(title="散文", content="私有範文")
        self.book.style_samples.create(title="未採用", content="另一段", is_active=False)
        self.recap(1, "舊票")
        self.recap(2, "已失效", stale=True)
        self.recap(13, "未來")
        with patch("books.services.complete_chat") as provider:
            data = self.post({"mode": "expand"}, self.preview).json()
            provider.assert_not_called()
        self.assertFalse(data["configured"])
        self.assertEqual(data["characters"], ["小青"])
        self.assertEqual(data["props"], ["船票"])
        self.assertEqual(data["samples"], [{"title": "散文", "chars": 4}])
        self.assertEqual(len(data["recaps"]), 1)
        self.assertIn("舊票", data["recaps"][0])
        self.assertGreater(data["cost"]["recap"], 0)
        self.assertGreater(data["cost"]["notes"], 0)
        self.assertEqual(data["cost"]["total"], sum(data["cost"][k] for k in ("chapter", "recap", "notes")))
        self.assertGreater(data["input_chars"], len(self.chapter.content))
        self.assertFalse(AiCallLog.objects.exists())
        self.check_balance(0)

    def test_smart_memory_honours_cast_and_finds_old_events_but_excludes_future_and_resolved(self):
        book = self.book
        lead = book.characters.create(name="阿英", role=Character.Role.LEAD)
        named = book.characters.create(name="小青")
        book.characters.create(name="配角")
        assigned = book.characters.create(name="站長")
        assigned.chapters.add(self.chapter)
        CharacterLink.objects.create(source=lead, target=named, label="姊妹")
        old = self.recap(1, "海中小島與船票")
        for i in range(2, 11):
            self.recap(i, "山林" * 500)
        book.characters.create(name="海上").chapters.add(old)
        future = self.recap(13, "未來劇情")
        book.threads.create(chapter=old, text="問票價")
        book.threads.create(chapter=future, text="未來伏筆")
        book.threads.create(resolved=True, text="已回收")
        self.assertNotIn("問票價", book_context(book, self.chapter))
        self.client.post(reverse("books:story_tools", args=[book.pk]), {"action": "smart", "smart": "on"})
        data = self.post({}, self.preview).json()
        self.assertEqual(data["characters"], ["阿英", "小青", "站長"])
        self.assertEqual(data["threads"], ["問票價"])
        self.assertIn("海中小島與船票", data["recaps"][0])
        self.assertIn("往事 10", data["recaps"][-1])
        book.refresh_from_db()
        context = book_context(book, self.chapter)
        for needle in ("姊妹", "問票價", "狀態 10"):
            self.assertIn(needle, context)
        for needle in ("未來劇情", "已回收", "未來伏筆", "配角"):
            self.assertNotIn(needle, context)

    def test_selected_text_is_a_suggestion_only_and_same_quote_cannot_charge_twice(self):
        with patch("books.services.complete_chat", return_value='{"text":"她撿起了船票。"}') as provider:
            payload = self.quoted(self.edit)
            provider.assert_not_called()
            response = self.post(payload)
            self.assertEqual(response.json()["text"], "她撿起了船票。")
            self.assertEqual(self.post(payload).status_code, 409)
            provider.assert_called_once()
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.content, "🌊小青找到船票。")
        self.assertEqual(StoryRun.objects.get().report, {})
        self.assertEqual(AiCallLog.objects.get().charged_credits, 1)
        self.check_balance(1)

    def test_review_is_private_and_adding_a_suggestion_is_an_independent_action(self):
        response = {"issues": ["重複場景"], "threads": ["<script>未回收的船票</script>"]}
        with patch("books.services.complete_chat", return_value=json.dumps(response)):
            payload = self.quoted({"action": "review"})
            self.assertEqual(self.post(payload).status_code, 200)
        self.assertFalse(self.book.threads.exists())
        page = self.client.get(reverse("books:story_tools", args=[self.book.pk]))
        self.assertContains(page, "&lt;script&gt;未回收的船票")
        self.assertNotContains(page, "<script>未回收的船票")
        self.check_balance(1)

    def test_invalid_results_and_upstream_failures_never_charge(self):
        payload = self.quoted({"action": "review"})
        for response in ("{}", "x", '{"issues":[1],"threads":[]}', '{"issues":[],"threads":[""]}'):
            with patch("books.services.complete_chat", return_value=response):
                self.assertEqual(self.post(payload).status_code, 502)
        with patch("books.services.complete_chat", side_effect=services.LlmError("offline")):
            self.assertEqual(self.post(payload).status_code, 502)
        with patch("books.story_ai.acquire_generation_slot", side_effect=SlotUnavailable("user")):
            self.assertEqual(self.post(payload).status_code, 429)
        self.assertFalse(StoryRun.objects.exists())
        self.check_balance(0)

    def test_bad_modes_ranges_and_extra_charges_rejected_before_model(self):
        with patch("books.services.complete_chat") as provider:
            for bad in ({"mode": "other"}, {"mode": "tone"}, {"text": ""}, {"text": "長" * 3001}, {"offset": True}):
                self.assertEqual(self.post({**self.edit, **bad}).status_code, 400)
            self.assertEqual(self.post({**self.edit, "offset": 0}).status_code, 409)
            payload = self.quoted(self.edit)
            self.assertEqual(self.post({**payload, "quote": "wrong"}).status_code, 409)
            self.model.rate_per_kchars += 5
            self.model.save()
            self.assertEqual(self.post(payload).status_code, 409)
            User.objects.filter(pk=self.user.pk).update(credits=0)
            self.assertEqual(self.post(self.edit).status_code, 402)
            provider.assert_not_called()

    def test_changed_manuscript_during_call_preserved_and_not_charged(self):
        def edit_elsewhere(*args, **kwargs):
            Chapter.objects.filter(pk=self.chapter.pk).update(content="來自另一分頁")
            return '{"text":"新段落"}'

        with patch("books.services.complete_chat", side_effect=edit_elsewhere):
            self.assertEqual(self.post(self.quoted(self.edit)).status_code, 409)
        self.assertEqual(self.book.chapters.get().content, "來自另一分頁")
        self.check_balance(0)

    def test_owner_and_age_checks_cover_every_endpoint(self):
        urls = [self.assist, self.preview]
        reader = User.objects.create_user(username="reader", birth_date="1990-01-01")
        self.client.force_login(reader)
        for url in urls:
            self.assertEqual(self.post(self.edit, url).status_code, 404)
        self.client.force_login(self.user)
        self.book.genre = Genre.objects.create(name="限制閱讀", is_age_restricted=True)
        self.book.save()
        User.objects.filter(pk=self.user.pk).update(birth_date=None)
        for url in urls:
            self.assertEqual(self.post(self.edit, url).status_code, 403)
        self.check_balance(0)
