"""參考範文：資料模型、提示注入、寫入規則、作者頁、自動儲存、工作台提示、副本與匯出。"""
import json
import re
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import patch

from django.apps import apps
from django.contrib import admin as django_admin
from django.db import IntegrityError, connection
from django.test import Client, RequestFactory, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.lifecycle import account_export
from accounts.models import User
from audit.models import ActivityLog
from books import services
from books.duplication import duplicate_book
from books.models import Book, Chapter, LlmModel
from books.sample_models import StyleSample, sample_fingerprint
from books.samples import (
    MAX_SAMPLE_CHARS,
    MAX_SAMPLES_PER_BOOK,
    SAMPLE_CONTEXT_LIMIT,
    SampleError,
    _sample_block,
    create_sample,
    remove_sample,
    sample_version,
    style_sample_context,
    style_sample_stats,
    update_sample,
)
from core.defaults import DEFAULT_SITE_TEXTS
from core.models import SiteText
from core.sample_defaults import SAMPLE_SITE_TEXTS
from core.testing import lock_conflict


class SampleFixtureMixin:
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username="sample-author", birth_date="1990-01-01", credits=100)
        cls.other = User.objects.create_user(username="sample-other", birth_date="1990-01-01", credits=100)
        cls.model = LlmModel.objects.create(name="模型", vendor="Test", openrouter_id="test/sample", rate_per_kchars=10)
        cls.book = Book.objects.create(owner=cls.user, title="範文測試", default_model=cls.model)
        cls.chapter = Chapter.objects.create(book=cls.book, order=1, title="開場")


class StyleSampleModelTests(SampleFixtureMixin, TestCase):
    def test_fingerprint_follows_content_and_duplicates_within_a_book_are_rejected(self):
        sample = StyleSample.objects.create(book=self.book, content="海風吹過。")
        self.assertEqual(sample.fingerprint, sample_fingerprint("海風吹過。"))
        self.assertTrue(sample.is_active)
        sample.content = "改過的範文。"
        sample.save()
        self.assertEqual(sample.fingerprint, sample_fingerprint("改過的範文。"))
        with self.assertRaises(IntegrityError):
            StyleSample.objects.create(book=self.book, content="改過的範文。")

    def test_same_content_in_another_book_is_allowed_and_samples_die_with_the_book(self):
        other_book = Book.objects.create(owner=self.other, title="別人的書")
        StyleSample.objects.create(book=self.book, content="共用的段落。")
        StyleSample.objects.create(book=other_book, content="共用的段落。")
        other_book.delete()
        self.assertEqual(StyleSample.objects.count(), 1)


class StyleSampleContextTests(SampleFixtureMixin, TestCase):
    def test_active_samples_open_the_message_ahead_of_the_book_context(self):
        StyleSample.objects.create(book=self.book, title="海風", focus="短句", content="海風吹過。")
        StyleSample.objects.create(book=self.book, content="第二篇範文。")
        StyleSample.objects.create(book=self.book, content="停用的範文。", is_active=False)
        StyleSample.objects.create(book=Book.objects.create(owner=self.other, title="別本"), content="別本的範文。")
        message = services.generation_messages(self.book, self.chapter, 3000, "多寫雨")[-1]["content"]
        heading = message.index("參考範文（作者提供的文風範例，共 2 篇）：請學習範文的敘事視角與人稱")
        # 長篇參考資料放在最前面，作品脈絡（以前一章結尾收尾）才能緊貼「現在請撰寫」。
        self.assertEqual(heading, 0)
        self.assertLess(heading, message.index("書名：《範文測試》"))
        self.assertLess(message.index("書名：《範文測試》"), message.index("現在請撰寫第一章〈開場〉"))
        self.assertLess(
            message.index("〔範文一〕《海風》（想學的重點：短句）\n海風吹過。"),
            message.index("〔範文二〕\n第二篇範文。"),
        )
        self.assertIn("不得沿用範文的情節、人名、地名、物件或任何具體句子", message)
        self.assertNotIn("停用的範文", message)
        self.assertNotIn("別本的範文", message)
        self.assertLess(message.index("現在請撰寫"), message.index("多寫雨"))

    def test_previous_chapter_tail_stays_next_to_the_writing_instruction(self):
        Chapter.objects.filter(pk=self.chapter.pk).update(content="上一章的結尾，雨停了。", status=Chapter.Status.DONE)
        target = Chapter.objects.create(book=self.book, order=2, title="續章")
        StyleSample.objects.create(book=self.book, content="範文正文。")
        message = services.generation_messages(self.book, target, 3000)[-1]["content"]
        closing = message.index("（參考範文到此為止；以下是本書的設定與前情，請接續本書的劇情。）")
        self.assertLess(message.index("範文正文。"), closing)
        self.assertLess(closing, message.index("書名：《範文測試》"))
        tail = message.index("前一章（第一章）結尾節錄：\n…上一章的結尾，雨停了。")
        writing = message.index("現在請撰寫第二章〈續章〉")
        self.assertLess(tail, writing)
        self.assertNotIn("範文", message[tail:writing])
        self.assertIn("故事內容一律以下方的本書設定、前情與本章提示為準", message)
        reminder = message.index("文風比照開頭的參考範文；情節、人物與設定一律以本書為準，不得沿用範文內容。")
        self.assertLess(writing, reminder)
        self.assertLess(reminder, message.index("篇幅：至少 3000 字"))

    def test_expansion_messages_carry_the_samples_before_the_original_text(self):
        Chapter.objects.filter(pk=self.chapter.pk).update(content="原文。", status=Chapter.Status.DONE)
        self.chapter.refresh_from_db()
        StyleSample.objects.create(book=self.book, content="範文甲。")
        message = services.expansion_messages(self.book, self.chapter, 4000)[-1]["content"]
        heading = message.index("參考範文（作者提供的文風範例，共 1 篇）")
        self.assertLess(heading, message.index("書名：《範文測試》"))
        self.assertLess(heading, message.index("請整章擴寫加長"))
        reminder = message.index("文風比照開頭的參考範文")
        self.assertLess(message.index("請整章擴寫加長"), reminder)
        self.assertLess(reminder, message.index("擴寫後的篇幅"))

    def test_no_samples_means_no_heading_and_one_query(self):
        with self.assertNumQueries(1):
            self.assertEqual(style_sample_context(self.book), "")
        message = services.generation_messages(self.book, self.chapter, 3000)[-1]["content"]
        self.assertNotIn("參考範文", message)
        self.assertNotIn("文風比照開頭", message)

    def test_context_caps_total_length_and_notes_the_omitted_samples(self):
        for text in ("甲", "乙", "丙"):
            StyleSample.objects.create(book=self.book, content=text * 6000)
        context = style_sample_context(self.book)
        self.assertIn("共 2 篇）", context)
        self.assertIn("〔範文二〕", context)
        self.assertNotIn("〔範文三〕", context)
        self.assertNotIn("丙丙丙", context)
        self.assertLess(
            context.index("（另有 1 篇範文因篇數或長度上限未附上。）"), context.index("（參考範文到此為止"),
        )
        self.assertLessEqual(len(context), SAMPLE_CONTEXT_LIMIT + 400)

    def test_an_oversized_sample_is_clipped_so_the_prompt_stays_bounded(self):
        StyleSample.objects.create(book=self.book, content="長" * (MAX_SAMPLE_CHARS + 5_000))
        StyleSample.objects.create(book=self.book, content="短篇範文。")
        context = style_sample_context(self.book)
        self.assertIn("長" * MAX_SAMPLE_CHARS + "…（本篇過長，後略）", context)
        self.assertNotIn("長" * (MAX_SAMPLE_CHARS + 1), context)
        # 單篇上限等於合計額度：截斷後的長範文用滿額度，後面的整篇略過並註明。
        self.assertIn("（另有 1 篇範文因篇數或長度上限未附上。）", context)
        self.assertNotIn("短篇範文。", context)
        self.assertLess(len(context), SAMPLE_CONTEXT_LIMIT + 1_000)

    def test_overlong_title_and_focus_are_clipped(self):
        # 資料庫的欄位長度存不進這麼長的值，直接驗組成區塊的函式。
        block = _sample_block(1, StyleSample(title="題" * 300, focus="點" * 900, content="範文。"))
        self.assertIn("《" + "題" * 80 + "》", block)
        self.assertNotIn("題" * 81, block)
        self.assertNotIn("點" * 201, block)

    def test_samples_beyond_the_count_limit_are_left_out_and_noted(self):
        StyleSample.objects.bulk_create([
            StyleSample(book=self.book, content=f"範文{index}", fingerprint=sample_fingerprint(f"範文{index}"))
            for index in range(MAX_SAMPLES_PER_BOOK + 2)
        ])
        context = style_sample_context(self.book)
        self.assertIn(f"共 {MAX_SAMPLES_PER_BOOK} 篇）", context)
        self.assertNotIn("〔範文六〕", context)
        self.assertIn("（另有 2 篇範文因篇數或長度上限未附上。）", context)

    def test_stats_count_only_active_samples_in_one_query(self):
        StyleSample.objects.create(book=self.book, content="一二三四五")
        StyleSample.objects.create(book=self.book, content="六七八九十一二三四五六七八九十")
        StyleSample.objects.create(book=self.book, content="停用", is_active=False)
        with self.assertNumQueries(1):
            self.assertEqual(style_sample_stats(self.book), {"count": 2, "chars": 20})
        self.assertEqual(style_sample_stats(Book.objects.create(owner=self.other, title="空")), {"count": 0, "chars": 0})


class StyleSampleServiceTests(SampleFixtureMixin, TestCase):
    def add(self, content, **extra):
        fields = {"title": "", "focus": "", "is_active": True, **extra}
        return create_sample(self.book, content=content, **fields)

    def test_service_rejects_over_long_content_even_without_the_form(self):
        with self.assertRaises(SampleError) as failure:
            self.add("字" * (MAX_SAMPLE_CHARS + 1), is_active=False)
        self.assertEqual(failure.exception.code, "too_long")
        self.assertIn(f"{MAX_SAMPLE_CHARS:,}", failure.exception.message())
        self.assertFalse(StyleSample.objects.exists())
        sample, _ = self.add("字" * MAX_SAMPLE_CHARS, is_active=False)
        with self.assertRaises(SampleError):
            update_sample(
                self.book, sample, title="", focus="", content="字" * (MAX_SAMPLE_CHARS + 1), is_active=False,
            )
        self.assertEqual(StyleSample.objects.get(pk=sample.pk).content, "字" * MAX_SAMPLE_CHARS)

    def test_a_single_sample_can_use_the_whole_active_budget(self):
        # 提示長度由啟用合計決定，單篇上限另外卡得比它小沒有意義；一篇長範文可以用滿整份額度。
        self.assertEqual(MAX_SAMPLE_CHARS, SAMPLE_CONTEXT_LIMIT)
        sample, created = self.add("長" * SAMPLE_CONTEXT_LIMIT)
        self.assertTrue(created)
        self.assertEqual(len(sample.content), 15_000)
        with self.assertRaises(SampleError) as failure:
            self.add("短篇")
        self.assertEqual(failure.exception.code, "budget")
        with self.assertRaises(SampleError) as failure:
            self.add("字" * (SAMPLE_CONTEXT_LIMIT + 1), is_active=False)
        self.assertEqual(failure.exception.code, "too_long")
        self.assertIn("15,000", failure.exception.message())

    def test_sixth_sample_is_rejected_without_writing(self):
        for index in range(5):
            self.add(f"範文{index}")
        with self.assertRaises(SampleError) as failure:
            self.add("第六篇")
        self.assertEqual((failure.exception.code, failure.exception.status), ("too_many", 200))
        self.assertEqual(self.book.style_samples.count(), 5)
        self.assertIn("最多 5 篇", failure.exception.message())

    def test_active_total_is_capped_but_inactive_samples_do_not_count(self):
        self.add("甲" * 6000)
        self.add("乙" * 6000)
        with self.assertRaises(SampleError) as failure:
            self.add("丙" * 4000)
        self.assertEqual(failure.exception.code, "budget")
        self.assertIn("15,000", failure.exception.message())
        third, created = self.add("丙" * 4000, is_active=False)
        self.assertTrue(created)
        with self.assertRaises(SampleError):
            update_sample(self.book, third, title="", focus="", content=third.content, is_active=True)
        self.add("丁" * 3000)   # 12,000 + 3,000 剛好等於上限，允許

    def test_duplicate_content_returns_the_existing_sample(self):
        first, created = self.add("相同的段落。", title="第一次")
        again, created_again = self.add("相同的段落。", title="第二次")
        self.assertEqual((created, created_again, again.pk, again.title), (True, False, first.pk, "第一次"))
        self.assertEqual(self.book.style_samples.count(), 1)

    def test_updating_into_another_samples_content_is_rejected_and_updates_keep_fingerprint_current(self):
        first, _ = self.add("第一篇。")
        second, _ = self.add("第二篇。")
        with self.assertRaises(SampleError) as failure:
            update_sample(self.book, second, title="", focus="", content="第一篇。", is_active=True)
        self.assertEqual(failure.exception.code, "duplicate")
        updated = update_sample(self.book, second, title="新標題", focus="節奏", content="第二篇改寫。", is_active=False)
        self.assertEqual((updated.title, updated.focus, updated.is_active), ("新標題", "節奏", False))
        self.assertEqual(updated.fingerprint, sample_fingerprint("第二篇改寫。"))
        self.assertEqual(StyleSample.objects.get(pk=first.pk).content, "第一篇。")

    def test_lock_conflict_is_reported_as_busy_and_nothing_is_written(self):
        with patch.object(StyleSample.objects, "create", side_effect=lock_conflict()):
            with self.assertRaises(SampleError) as failure:
                self.add("被鎖住的範文")
        self.assertEqual((failure.exception.code, failure.exception.status), ("busy", 409))
        self.assertFalse(StyleSample.objects.exists())

    def test_remove_deletes_the_sample_and_does_not_touch_the_book_timestamp(self):
        sample, _ = self.add("要刪的範文")
        before = Book.objects.get(pk=self.book.pk).updated_at
        remove_sample(self.book, sample)
        self.assertFalse(StyleSample.objects.filter(pk=sample.pk).exists())
        self.assertEqual(Book.objects.get(pk=self.book.pk).updated_at, before)


class SampleTextTests(TestCase):
    def test_sample_texts_are_registered_and_the_migration_preserves_custom_copy(self):
        for key in SAMPLE_SITE_TEXTS:
            self.assertEqual(DEFAULT_SITE_TEXTS[key], SAMPLE_SITE_TEXTS[key], key)
        migration = import_module("core.migrations.0076_sample_texts")
        SiteText.objects.update_or_create(key="sample.title", defaults={"text": "自訂範文標題"})
        SiteText.objects.filter(key="sample.save").delete()
        migration.seed(apps, SimpleNamespace(connection=connection))
        self.assertEqual(SiteText.objects.get(key="sample.title").text, "自訂範文標題")
        self.assertEqual(SiteText.objects.get(key="sample.save").text, "儲存範文")


class StyleSamplePageTests(SampleFixtureMixin, TestCase):
    def setUp(self):
        self.url = reverse("books:book_samples", args=[self.book.pk])
        self.add_url = reverse("books:sample_add", args=[self.book.pk])
        self.client.force_login(self.user)

    def post_add(self, content, **extra):
        return self.client.post(self.add_url, {"title": "", "focus": "", "content": content, "is_active": "on", **extra})

    def test_page_is_owner_only(self):
        sample = StyleSample.objects.create(book=self.book, content="作者的範文")
        self.assertContains(self.client.get(self.url), "作者的範文")
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertEqual(self.post_add("闖入").status_code, 404)
        self.assertEqual(
            self.client.post(reverse("books:sample_save", args=[self.book.pk, sample.pk]), {"content": "改"}).status_code, 404,
        )
        self.assertEqual(self.client.post(reverse("books:sample_delete", args=[self.book.pk, sample.pk])).status_code, 404)
        self.assertEqual(StyleSample.objects.get(pk=sample.pk).content, "作者的範文")

    def test_add_normalizes_newlines_redirects_and_audits_without_content(self):
        response = self.post_add("第一段\r\n\r\n\r\n\r\n第二段\r\n", title="海風", focus="短句")
        sample = StyleSample.objects.get()
        self.assertRedirects(response, f"{self.url}#sample-{sample.pk}", fetch_redirect_response=False)
        self.assertEqual((sample.title, sample.focus, sample.content, sample.is_active), ("海風", "短句", "第一段\n\n第二段", True))
        page = self.client.get(self.url)
        self.assertContains(page, "已新增範文。")
        self.assertContains(page, "啟用中的範文 1 篇、合計 8 字；全書最多 5 篇、啟用合計 15,000 字，單篇 15,000 字以內")
        event = ActivityLog.objects.get(action="book.style_sample_added")
        self.assertEqual(event.details["sample_id"], sample.pk)
        self.assertEqual(event.details["chars"], 8)
        self.assertNotIn("第一段", str(event.details))

    def test_over_long_content_is_reported_and_kept_without_saving(self):
        too_long = "字" * (MAX_SAMPLE_CHARS + 1)
        response = self.post_add(too_long)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(StyleSample.objects.exists())
        self.assertContains(response, f"範文超過單篇 {MAX_SAMPLE_CHARS:,} 字上限")
        self.assertContains(response, too_long)
        self.assertContains(response, f'data-char-limit="{MAX_SAMPLE_CHARS}"')
        # 長文欄位不輸出原生 maxlength，貼上超長內容時才不會被瀏覽器默默截掉。
        textareas = re.findall(r'<textarea[^>]*name="content"[^>]*>', response.content.decode())
        self.assertTrue(textareas)
        self.assertFalse([tag for tag in textareas if "maxlength" in tag])

    def test_a_full_chapter_length_sample_can_be_pasted_in_one_piece(self):
        response = self.post_add("段" * 15_000)
        self.assertEqual(response.status_code, 302)
        sample = StyleSample.objects.get()
        self.assertRedirects(response, f"{self.url}#sample-{sample.pk}", fetch_redirect_response=False)
        self.assertEqual(len(sample.content), 15_000)
        self.assertContains(self.client.get(self.url), 'data-char-limit="15000"')

    def test_blank_content_is_a_required_error(self):
        response = self.post_add("  \r\n\r\n ")
        self.assertContains(response, "請貼上範文內容。")
        self.assertFalse(StyleSample.objects.exists())

    def test_over_long_title_or_focus_is_rejected_and_kept(self):
        response = self.post_add("內容", title="標" * 81)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "標" * 81)
        self.assertFalse(StyleSample.objects.exists())
        self.assertEqual(self.post_add("內容", focus="點" * 201).status_code, 200)
        self.assertFalse(StyleSample.objects.exists())

    def test_sixth_sample_and_budget_overflow_show_errors_and_keep_the_draft(self):
        for index in range(5):
            StyleSample.objects.create(book=self.book, content=f"既有{index}")
        response = self.post_add("第六篇草稿")
        self.assertContains(response, "全書最多 5 篇範文")
        self.assertContains(response, "第六篇草稿")
        StyleSample.objects.all().delete()
        StyleSample.objects.create(book=self.book, content="甲" * 6000)
        StyleSample.objects.create(book=self.book, content="乙" * 6000)
        response = self.post_add("丙" * 4000)
        self.assertContains(response, "啟用中的範文合計會超過 15,000 字")
        self.assertEqual(StyleSample.objects.count(), 2)

    def test_duplicate_content_is_not_added_twice_and_tells_the_author(self):
        existing = StyleSample.objects.create(book=self.book, content="相同的段落。")
        response = self.post_add("相同的段落。")
        self.assertRedirects(response, f"{self.url}#sample-{existing.pk}", fetch_redirect_response=False)
        self.assertEqual(StyleSample.objects.count(), 1)
        self.assertContains(self.client.get(self.url), "沒有重複新增")

    def test_save_updates_fields_and_toggles_activation(self):
        sample = StyleSample.objects.create(book=self.book, content="原文")
        response = self.client.post(
            reverse("books:sample_save", args=[self.book.pk, sample.pk]),
            {"title": "新標題", "focus": "節奏", "content": "改寫後"},
        )
        self.assertRedirects(response, f"{self.url}#sample-{sample.pk}", fetch_redirect_response=False)
        sample.refresh_from_db()
        self.assertEqual((sample.title, sample.focus, sample.content, sample.is_active), ("新標題", "節奏", "改寫後", False))
        page = self.client.get(self.url).content.decode()
        # 「未帶入」標記一直在卡片裡供自動儲存切換；停用時才顯示。
        self.assertIn('<span data-sample-inactive> · <span class="samples-tag">未帶入</span></span>', page)
        self.assertEqual(ActivityLog.objects.filter(action="book.style_sample_updated").count(), 1)

    def test_native_post_conflict_retains_the_draft_and_its_original_version(self):
        sample = StyleSample.objects.create(book=self.book, content="原稿")
        old = sample_version(sample)
        url = reverse("books:sample_save", args=[self.book.pk, sample.pk])
        self.assertContains(self.client.get(self.url), f'name="expected_version" value="{old}"')
        StyleSample.objects.filter(pk=sample.pk).update(title="其他分頁命名")
        invalid = self.client.post(url, {"content": "", "expected_version": old})
        self.assertContains(invalid, f'name="expected_version" value="{old}"')
        response = self.client.post(url, {"content": "要複製的原稿", "expected_version": old})
        self.assertContains(response, "要複製的原稿", status_code=409)
        self.assertContains(response, SAMPLE_SITE_TEXTS["sample.conflict"][1], status_code=409)
        self.assertContains(response, f'name="expected_version" value="{old}"', status_code=409)
        sample.refresh_from_db()
        self.assertEqual((sample.title, sample.content), ("其他分頁命名", "原稿"))

    def test_delete_needs_confirmation_then_removes(self):
        sample = StyleSample.objects.create(book=self.book, content="要刪的")
        delete_url = reverse("books:sample_delete", args=[self.book.pk, sample.pk])
        self.assertNotContains(self.client.get(self.url), "確認刪除這篇範文？")
        confirm = self.client.get(f"{self.url}?delete={sample.pk}")
        self.assertContains(confirm, "確認刪除這篇範文？")
        self.assertContains(confirm, delete_url)
        self.assertRedirects(self.client.post(delete_url), self.url, fetch_redirect_response=False)
        self.assertFalse(StyleSample.objects.exists())
        self.assertEqual(self.client.post(delete_url).status_code, 404)
        self.assertContains(self.client.get(self.url), "已刪除範文。")

    def test_delete_links_stay_on_the_samples_page_after_a_failed_post(self):
        sample = StyleSample.objects.create(book=self.book, content="既有範文")
        expected = f'href="{self.url}?delete={sample.pk}#sample-confirm"'
        save_url = reverse("books:sample_save", args=[self.book.pk, sample.pk])
        # 失敗時頁面是在 POST 網址上重繪的；相對的 ?delete= 會解析到只收 POST 的網址而回 405。
        too_long = "字" * (MAX_SAMPLE_CHARS + 1)
        for response in (self.post_add(too_long), self.client.post(save_url, {"content": too_long})):
            self.assertContains(response, expected)
            self.assertNotContains(response, 'href="?delete=')

    def test_invalid_delete_query_is_ignored(self):
        foreign = StyleSample.objects.create(book=Book.objects.create(owner=self.other, title="別本"), content="x")
        for value in ("abc", "999999", str(foreign.pk)):
            response = self.client.get(f"{self.url}?delete={value}")
            self.assertEqual(response.status_code, 200)
            self.assertNotContains(response, "確認刪除這篇範文？")

    def test_lock_conflict_returns_409_and_keeps_the_draft(self):
        with patch.object(StyleSample.objects, "create", side_effect=lock_conflict()):
            response = self.post_add("鎖住的草稿")
        self.assertEqual(response.status_code, 409)
        self.assertContains(response, "目前有另一筆修改正在儲存", status_code=409)
        self.assertContains(response, "鎖住的草稿", status_code=409)

    def with_the_book_deleted_first(self, service):
        """包住寫入服務：頁面已經查到作品、還沒寫入的那一瞬間，另一個分頁把整本書刪了。"""
        def wrapper(book, *args, **kwargs):
            Book.objects.filter(pk=book.pk).delete()
            return service(book, *args, **kwargs)

        self.client.raise_request_exception = False   # 沒接住的例外照正式環境回 500
        return wrapper

    def test_adding_to_a_book_deleted_meanwhile_is_a_404(self):
        with patch("books.sample_views.create_sample", self.with_the_book_deleted_first(create_sample)):
            response = self.post_add("書已經不在了")
        self.assertEqual(response.status_code, 404)

    def test_saving_in_a_book_deleted_meanwhile_is_a_404(self):
        sample = StyleSample.objects.create(book=self.book, content="原本的範文")
        save_url = reverse("books:sample_save", args=[self.book.pk, sample.pk])
        with patch("books.sample_views.update_sample", self.with_the_book_deleted_first(update_sample)):
            response = self.client.post(save_url, {"content": "改過的範文", "is_active": "on"})
        self.assertEqual(response.status_code, 404)

    def test_deleting_from_a_book_deleted_meanwhile_is_a_404(self):
        sample = StyleSample.objects.create(book=self.book, content="原本的範文")
        delete_url = reverse("books:sample_delete", args=[self.book.pk, sample.pk])
        with patch("books.sample_views.remove_sample", self.with_the_book_deleted_first(remove_sample)):
            response = self.client.post(delete_url)
        self.assertEqual(response.status_code, 404)

    def test_samples_page_keeps_the_studio_tabs_with_samples_current(self):
        html = self.client.get(self.url).content.decode()
        navigation = html.split('class="subnav-inner"', 1)[1].split("</nav>", 1)[0]
        studio = reverse("books:studio", args=[self.book.pk])
        for tab in ("write", "settings", "characters", "props", "book"):
            self.assertIn(f'href="{studio}?tab={tab}"', navigation)
        # 這一頁沒有 studio.js，頁籤都是一般連結，回工作台時由工作台轉到最後編輯的章節。
        self.assertNotIn("data-tab-link", navigation)
        current = re.search(r'<a href="([^"]+)"[^>]*aria-current="page"', navigation)
        self.assertEqual(current.group(1), self.url)
        order = [href.rsplit("?tab=", 1)[1] if "?tab=" in href else "samples"
                 for href in re.findall(r'<a href="([^"]+)"', navigation)]
        self.assertEqual(order, ["write", "characters", "props", "samples", "settings", "book"])
        response = self.client.get(f"{studio}?tab=settings")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response["Location"].endswith("?tab=settings"))

    def test_samples_page_keeps_the_studio_topbar_with_the_autosave_status(self):
        response = self.client.get(self.url)
        html = response.content.decode()
        topbar = html[html.index('class="workspace-topbar"'):html.index('class="workspace-navigation"')]
        self.assertIn(self.book.title, topbar)
        for name in ("books:setting_history", "books:book_recaps"):
            self.assertIn(f'href="{reverse(name, args=[self.book.pk])}"', topbar)
        # 作品標籤與作品封面放在工作台的全局設定欄，不在頂列。
        for name in ("books:book_tags", "books:book_cover"):
            self.assertNotIn(f'href="{reverse(name, args=[self.book.pk])}"', topbar)
        # 匯出稿件只在工作台的「瀏覽全文」分頁。
        self.assertNotIn("data-book-export", html)
        # 已存在的範文會自動儲存，頂列和工作台一樣顯示儲存狀態。
        self.assertIn('id="workspace-save-status"', topbar)
        self.assertIn("修改會自動儲存", topbar)
        self.assertIn('id="workspace-save-retry"', topbar)
        self.assertNotIn("/js/studio.js", html)
        scripts = re.findall(r'<script src="[^"]*/js/([\w-]+)\.js[^"]*" nonce="[^"]+"></script>', html)
        self.assertLess(scripts.index("autosave"), scripts.index("samples"))
        self.assertNotIn("book-export", scripts)
        self.assertIn(f'<a href="{reverse("books:my_books")}" aria-current="page">', html)

    def test_forms_use_form_assist_and_show_the_empty_state(self):
        response = self.client.get(self.url)
        self.assertContains(response, "data-form-assist")
        self.assertContains(response, "data-unsaved-guard")
        self.assertContains(response, "還沒有範文。")
        self.assertContains(response, reverse("books:studio", args=[self.book.pk]))


class StyleSampleAutosaveTests(SampleFixtureMixin, TestCase):
    def setUp(self):
        self.client.force_login(self.user)
        self.sample = StyleSample.objects.create(book=self.book, content="原文")
        self.url = reverse("api:sample", args=[self.book.pk, self.sample.pk])

    def patch(self, data, client=None):
        return (client or self.client).patch(self.url, data=json.dumps(data), content_type="application/json")

    def test_versioned_saves_reject_stale_cards_without_echoing_text_and_accept_retries(self):
        page = self.client.get(reverse("books:book_samples", args=[self.book.pk]))
        initial = page.context["rows"][0]["version"]
        self.assertEqual(initial, sample_version(self.sample))
        payload = {"expected_version": initial, "content": "新稿\r\n第一段"}
        saved = self.patch(payload)
        self.assertEqual(saved.status_code, 200)
        version = saved.json()["version"]
        self.assertNotEqual(version, initial)
        self.sample.refresh_from_db()
        self.assertEqual(version, sample_version(self.sample))
        timestamp = self.sample.updated_at
        # 重送已成功但可能未收到回應的第一筆，不視為舊分頁衝突。
        self.assertEqual(self.patch(payload).json()["version"], version)
        conflict = self.patch({"content": "稍後複製的草稿", "expected_version": initial})
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.json(), {"error": {
            "code": "conflict", "message": SAMPLE_SITE_TEXTS["sample.conflict"][1],
        }})
        self.sample.refresh_from_db()
        self.assertEqual(self.sample.updated_at, timestamp)
        self.assertEqual(self.sample.content, "新稿\n第一段")
        self.assertEqual(self.patch({"expected_version": version, "focus": "人物"}).status_code, 200)
        self.assertEqual(self.patch({"expected_version": version, "title": "錯誤"}).status_code, 409)

    def test_check_uses_the_row_read_under_the_write_lock_even_without_a_client_version(self):
        StyleSample.objects.filter(pk=self.sample.pk).update(is_active=False)
        with self.assertRaises(SampleError) as caught:
            update_sample(self.book, self.sample, title="舊資料", focus="", content="舊稿", is_active=True)
        self.assertEqual((caught.exception.code, caught.exception.status), ("conflict", 409))
        self.sample.refresh_from_db()
        self.assertEqual((self.sample.is_active, self.sample.content), (False, "原文"))

    def test_malformed_versions_do_not_disable_the_guard(self):
        for invalid in (None, [], "", 123, "x" * 64):
            with self.subTest(version=invalid):
                denied = self.patch({"expected_version": invalid, "content": "不得覆寫"})
                self.assertEqual(denied.status_code, 409)
                self.assertEqual(denied.json()["error"]["code"], "conflict")
        self.sample.refresh_from_db()
        self.assertEqual(self.sample.content, "原文")

    def test_patch_saves_normalized_fields_and_returns_the_refreshed_card(self):
        response = self.patch({"title": "海風", "focus": "短句", "content": "第一段\r\n\r\n\r\n第二段", "is_active": False})
        self.assertEqual(response.status_code, 200)
        self.sample.refresh_from_db()
        self.assertEqual(
            (self.sample.title, self.sample.focus, self.sample.content, self.sample.is_active),
            ("海風", "短句", "第一段\n\n第二段", False),
        )
        data = response.json()
        self.assertEqual(data["id"], self.sample.pk)
        self.assertEqual(data["label"], "海風")
        self.assertEqual(data["chars"], "8 字")
        self.assertFalse(data["is_active"])
        self.assertRegex(data["updated_at"], r"^\d{4}/\d{2}/\d{2} \d{2}:\d{2}$")
        self.assertTrue(data["budget"].startswith("啟用中的範文 0 篇、合計 0 字"))
        log = ActivityLog.objects.get(action="book.style_sample_updated")
        self.assertNotIn("第一段", json.dumps(log.details, ensure_ascii=False))

    def test_untitled_samples_keep_their_position_label_and_missing_fields_keep_current_values(self):
        StyleSample.objects.create(book=self.book, content="第二篇")
        second = self.book.style_samples.order_by("-pk").first()
        response = self.client.patch(
            reverse("api:sample", args=[self.book.pk, second.pk]),
            data=json.dumps({"focus": "對白"}), content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        second.refresh_from_db()
        self.assertEqual((second.focus, second.content, second.is_active), ("對白", "第二篇", True))
        self.assertEqual(response.json()["label"], "範文 2")
        self.assertTrue(response.json()["budget"].startswith("啟用中的範文 2 篇、合計 5 字"))

    def test_rejected_edits_return_the_message_and_keep_the_saved_sample(self):
        StyleSample.objects.create(book=self.book, content="別篇")
        cases = [
            ({"content": "   "}, 400, "請貼上範文內容。"),
            ({"content": "字" * (MAX_SAMPLE_CHARS + 1)}, 400, f"範文超過單篇 {MAX_SAMPLE_CHARS:,} 字上限"),
            ({"content": "別篇"}, 400, "另一篇範文已有相同內容"),
        ]
        for data, status, message in cases:
            with self.subTest(data=str(data)[:20]):
                response = self.patch(data)
                self.assertEqual(response.status_code, status)
                self.assertIn(message, response.json()["error"]["message"])
        with patch.object(StyleSample, "save", side_effect=lock_conflict()):
            response = self.patch({"content": "鎖住"})
        self.assertEqual(response.status_code, 409)
        self.assertIn("目前有另一筆修改正在儲存", response.json()["error"]["message"])
        self.sample.refresh_from_db()
        self.assertEqual(self.sample.content, "原文")
        self.assertFalse(ActivityLog.objects.filter(action="book.style_sample_updated").exists())

    def test_only_the_owner_can_patch_with_a_csrf_token(self):
        self.client.force_login(self.other)
        self.assertEqual(self.patch({"content": "闖入"}).status_code, 404)
        self.client.logout()
        self.assertEqual(self.patch({"content": "匿名"}).status_code, 302)
        secure = Client(enforce_csrf_checks=True)
        secure.force_login(self.user)
        self.assertEqual(self.patch({"content": "沒有權杖"}, client=secure).status_code, 403)
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(self.url).status_code, 405)
        self.sample.refresh_from_db()
        self.assertEqual(self.sample.content, "原文")

    def test_page_marks_existing_samples_for_autosave_and_keeps_buttons_for_add_and_delete(self):
        html = self.client.get(reverse("books:book_samples", args=[self.book.pk])).content.decode()
        card = html[html.index(f'id="sample-{self.sample.pk}"'):]
        card = card[:card.index("</article>")]
        self.assertIn(f'data-sample-autosave="{self.url}"', card)
        # 自動儲存的表單由 samples.js 提醒未存修改；儲存鈕只留給沒有 JavaScript 的情況。
        self.assertNotIn("data-unsaved-guard", card)
        self.assertIn("data-sample-save", card)
        self.assertIn("data-sample-error", card)
        self.assertIn(reverse("books:sample_delete", args=[self.book.pk, self.sample.pk]).rsplit("/", 2)[0], html)
        add = html[html.index('aria-labelledby="sample-add-title"'):]
        add = add[:add.index("</section>")]
        self.assertIn("data-unsaved-guard", add)
        self.assertNotIn("data-sample-autosave", add)


class StyleSampleStudioTests(SampleFixtureMixin, TestCase):
    def setUp(self):
        self.client.force_login(self.user)
        self.studio_url = reverse("books:studio_chapter", args=[self.book.pk, self.chapter.pk])

    def test_studio_links_to_the_samples_page_and_reports_active_samples(self):
        response = self.client.get(self.studio_url)
        self.assertContains(response, reverse("books:book_samples", args=[self.book.pk]))
        self.assertContains(response, "尚未提供參考範文")
        StyleSample.objects.create(book=self.book, content="一二三四五六七八九十")
        StyleSample.objects.create(book=self.book, content="甲乙丙丁戊己庚辛壬癸甲乙丙丁戊己庚辛壬癸")
        StyleSample.objects.create(book=self.book, content="停用", is_active=False)
        response = self.client.get(self.studio_url)
        self.assertContains(response, "已帶入 2 篇參考範文（約 30 字），不另計費。")
        self.assertNotContains(response, "尚未提供參考範文")

    def test_samples_tab_sits_between_props_and_settings_and_leaves_the_settings_column(self):
        html = self.client.get(self.studio_url).content.decode()
        samples_url = reverse("books:book_samples", args=[self.book.pk])
        navigation = html.split('class="subnav-inner"', 1)[1].split("</nav>", 1)[0]
        tab = navigation.index(f'<a href="{samples_url}"')
        settings = navigation.index('data-tab-link="settings"')
        self.assertLess(navigation.index('data-tab-link="props"'), tab)
        self.assertLess(tab, settings)
        anchor = navigation[tab:navigation.index("</a>", tab)]
        self.assertIn("參考範文", anchor)
        # 範文頁是獨立頁面，用一般連結進出（studio.js 會先等自動儲存）；同頁切換只給工作台內的分頁。
        self.assertNotIn("data-tab-link", anchor)
        topbar = html[html.index('class="workspace-actions"'):html.index('class="workspace-navigation"')]
        start = html.index('class="workspace-models"')
        models = html[start:html.index("</aside>", start)]
        self.assertNotIn(samples_url, topbar)
        self.assertNotIn(samples_url, models)
        self.assertNotIn("管理參考範文", html)

    def test_tabs_follow_the_authors_order(self):
        html = self.client.get(self.studio_url).content.decode()
        samples_url = reverse("books:book_samples", args=[self.book.pk])
        story_url = reverse("books:story_tools", args=[self.book.pk]) + f"?chapter={self.chapter.pk}"
        navigation = html.split('class="subnav-inner"', 1)[1].split("</nav>", 1)[0]
        order = []
        for anchor in re.findall(r"<a [^>]*>", navigation):
            tab = re.search(r'data-tab-link="([^"]+)"', anchor)
            if tab:
                order.append(tab.group(1))
            elif f'href="{story_url}"' in anchor:
                order.append("story")
            else:
                order.append("samples" if f'href="{samples_url}"' in anchor else anchor)
        self.assertEqual(order, ["write", "characters", "props", "samples", "settings", "book", "story"])

    def test_studio_query_count_does_not_grow_with_samples(self):
        self.client.get(self.studio_url)
        with CaptureQueriesContext(connection) as before:
            self.client.get(self.studio_url)
        for index in range(5):
            StyleSample.objects.create(book=self.book, content=f"範文{index}" * 100)
        with CaptureQueriesContext(connection) as after:
            self.client.get(self.studio_url)
        self.assertEqual(len(before), len(after))


class StyleSampleIntegrationTests(SampleFixtureMixin, TestCase):
    def test_duplicate_book_copies_samples_independently(self):
        StyleSample.objects.create(book=self.book, title="甲", content="第一篇")
        StyleSample.objects.create(book=self.book, content="第二篇", is_active=False)
        copy = duplicate_book(self.book)
        copied = list(copy.style_samples.order_by("pk"))
        self.assertEqual([(s.title, s.content, s.is_active) for s in copied], [("甲", "第一篇", True), ("", "第二篇", False)])
        self.assertEqual(copied[0].fingerprint, sample_fingerprint("第一篇"))
        copied[0].content = "副本改寫"
        copied[0].save()
        self.assertEqual(self.book.style_samples.get(title="甲").content, "第一篇")

    def test_account_export_includes_samples(self):
        StyleSample.objects.create(book=self.book, title="甲", focus="短句", content="第一篇")
        exported = account_export(self.user)["books"][0]["style_samples"]
        self.assertEqual(len(exported), 1)
        self.assertEqual(
            {key: exported[0][key] for key in ("title", "focus", "content", "is_active")},
            {"title": "甲", "focus": "短句", "content": "第一篇", "is_active": True},
        )

    def test_admin_is_read_only_inspection(self):
        StyleSample.objects.create(book=self.book, content="巡檢用")
        model_admin = django_admin.site._registry[StyleSample]
        request = RequestFactory().get("/admin/")
        request.user = User.objects.create_superuser(username="root", password="x", birth_date="1980-01-01")
        self.assertFalse(model_admin.has_add_permission(request))
        self.assertFalse(model_admin.has_change_permission(request))
        self.assertFalse(model_admin.has_delete_permission(request))
        self.client.force_login(request.user)
        self.assertContains(self.client.get(reverse("admin:books_stylesample_changelist")), "巡檢用")
