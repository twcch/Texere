"""讀取成本回歸：書櫃查詢不隨作品增加，目錄與 AI 設定不載入全書正文。"""
import json
import re
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.models import CreditTransaction
from books.testing import publish_chapters
from core.models import SiteText
from core.texts import site_text

from .duplication import duplicate_book
from .idea_context import idea_story_version
from .journeys import resume_reading
from .llm.context import book_chat_context, book_context, chapters_context
from .models import Book, Chapter, Character, LlmModel, PromptPresetField, Prop
from .navigation import _reading_origin
from .reader_models import BookBookmark, ReadingProgress
from .samples import style_sample_context
from .utils import prompt_rows


class BookReadEfficiencyTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.author = get_user_model().objects.create_user(birth_date="1990-01-01", username="query-author")
        cls.book = Book.objects.create(owner=cls.author, title="查詢測試作品", is_public=True)
        cls.empty = Book.objects.create(owner=cls.author, title="尚未開始", is_public=True)
        cls.model = LlmModel.objects.create(name="測試模型", openrouter_id="test/model")
        cls.chapters = [
            Chapter.objects.create(
                book=cls.book, order=order, title=f"章名 {order}", status=status,
                word_count=100, content=f"正文 {order}\n\n" + "甲" * 4000 + " \n",
                prompt=f"設定 {order}", model_used=cls.model,
            )
            for order, status in enumerate(
                (Chapter.Status.DONE, Chapter.Status.DRAFT, Chapter.Status.DONE,
                 Chapter.Status.GENERATING), start=1,
            )
        ]
        publish_chapters(cls.chapters)
        cls.book.prompt_details.create(label="世界觀", value="作者的設定")
        for index in range(5):
            character = Character.objects.create(book=cls.book, name=f"角色 {index}")
            character.chapters.add(cls.chapters[0])
            prop = Prop.objects.create(book=cls.book, name=f"物件 {index}")
            prop.chapters.add(cls.chapters[0])

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_book_stats_are_one_query_and_exclude_unfinished_chapters(self):
        with self.assertNumQueries(1):
            books = list(Book.objects.with_chapter_stats().order_by("pk"))
            self.assertEqual(
                [(book.done_count, book.total_words, book.done_count) for book in books],
                [(2, 200, 2), (0, 0, 0)],
            )

        # 兩章字數相同、另有五個角色，不能因 DISTINCT 或多表 JOIN 算成 100 或 1000。
        with self.assertNumQueries(1):
            joined = Book.objects.with_chapter_stats().filter(characters__isnull=False).distinct()
            self.assertEqual([(b.done_count, b.total_words) for b in joined], [(2, 200)])

    def test_unannotated_book_stats_keep_working_without_loading_content(self):
        with CaptureQueriesContext(connection) as queries:
            self.assertEqual((self.book.done_count, self.book.total_words), (2, 200))
            self.assertEqual((self.empty.done_count, self.empty.total_words), (0, 0))
        self.assertEqual(len(queries), 4)
        self.assertTrue(all('"content"' not in query["sql"] for query in queries))

    def test_all_shelves_render_stats_in_the_book_query(self):
        self.client.force_login(self.author)
        CreditTransaction.objects.bulk_create([
            CreditTransaction(user=self.author, delta=delta, action="測試")
            for delta in (-2, -7, 4)
        ])
        for name in ("books:home", "books:shelf", "books:my_books"):
            with self.subTest(name=name), CaptureQueriesContext(connection) as queries:
                response = self.client.get(reverse(name))
            self.assertEqual(response.status_code, 200)
            chapter_queries = [q["sql"] for q in queries if 'FROM "books_chapter"' in q["sql"]]
            # 會員首頁的偏好與續讀都會檢查發布章節，分別計數以免掩蓋額外查詢。
            progress_queries = [sql for sql in chapter_queries if 'FROM "books_readingprogress"' in sql]
            taste_queries = [sql for sql in progress_queries if '"books_booktaglink"' in sql]
            resume_queries = [sql for sql in progress_queries if sql not in taste_queries]
            self.assertEqual(len(taste_queries), 1 if name == "books:home" else 0)
            self.assertEqual(len(resume_queries), 1 if name == "books:home" else 0)
            self.assertEqual(
                len(chapter_queries) - len(progress_queries),
                {"books:home": 4, "books:shelf": 2, "books:my_books": 1}[name],
            )
            self.assertTrue(all('"books_chapter"."content"' not in sql for sql in chapter_queries))
            if name == "books:my_books":
                self.assertEqual(response.context["total_used"], 9)
                for book in response.context["books"]:
                    self.assertIn("global_prompt", book.get_deferred_fields())

    def test_reader_and_reading_lists_only_load_public_author_fields(self):
        reader = get_user_model().objects.create_user(username="visitor", birth_date="1990-01-01")
        self.client.force_login(reader)
        BookBookmark.objects.create(user=reader, book=self.book)
        ReadingProgress.objects.create(user=reader, book=self.book, chapter=self.chapters[0], ratio=.25)
        page = self.client.get(reverse("books:reader", args=[self.book.pk]))
        books = [page.context["book"]]
        for tab in ("bookmarks", "recent"):
            page = self.client.get(reverse("books:reading_library"), {"tab": tab})
            books.append(page.context["reading_cards"][0]["book"])
        for book in books:
            self.assertIn("global_prompt", book.get_deferred_fields())
            self.assertTrue({"email", "password", "birth_date", "credits"} <= book.owner.get_deferred_fields())
            with self.assertNumQueries(0):
                self.assertEqual(book.author_name, self.author.username)

    def test_resume_and_return_read_access_and_published_order_in_one_query_each(self):
        reader = get_user_model().objects.create_user(username="returning", birth_date="1990-01-01")
        chapter = self.chapters[2]
        ReadingProgress.objects.create(user=reader, book=self.book, chapter=chapter, ratio=.36)
        # 最近一筆已不可讀時，必須先重新授權，再選擇前一筆仍可讀的進度。
        hidden = Book.objects.create(owner=self.author, title="已下架", is_public=False)
        hidden_chapter = publish_chapters(Chapter.objects.create(book=hidden, title="舊章", status="done"))
        ReadingProgress.objects.create(user=reader, book=hidden, chapter=hidden_chapter, ratio=.9)
        with self.assertNumQueries(1):
            resume = resume_reading(reader)
        self.assertEqual((resume["title"], resume["number"], resume["ratio"]), (self.book.title, 2, 36))
        site_text("journey.back_reading")
        site_text("journey.back_book")
        with self.assertNumQueries(1):
            origin = _reading_origin(reader, self.book.pk, chapter.pk)
        self.assertEqual(origin.url + "?resume=1", resume["url"])
        with self.assertNumQueries(1):
            self.assertIsNotNone(_reading_origin(reader, self.book.pk, None))
        with self.assertNumQueries(1):
            self.assertIsNone(_reading_origin(reader, hidden.pk, hidden_chapter.pk))

    def test_reader_loads_only_selected_content_and_keeps_completed_chapter_numbering(self):
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(reverse("books:reader_chapter", args=[self.book.pk, 2]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["chapter"].pk, self.chapters[2].pk)
        self.assertEqual([c.pk for c in response.context["chapters"]],
                         [self.chapters[0].pk, self.chapters[2].pk])
        self.assertContains(response, "正文 3")
        self.assertNotContains(response, "正文 1")
        body_queries = [q["sql"] for q in queries if '"books_chapter"."published_content"' in q["sql"]]
        self.assertEqual(len(body_queries), 1)
        self.assertIn(f'"books_chapter"."id" = {self.chapters[2].pk}', body_queries[0])
        for query in queries:
            self.assertNotIn('"books_chapter"."content"', query["sql"])
            self.assertNotIn('"books_chapter"."prompt"', query["sql"])
        self.assertEqual(
            self.client.get(reverse("books:reader_chapter", args=[self.book.pk, 3])).status_code,
            404,
        )

    def test_studio_redirect_only_reads_the_latest_chapter_id(self):
        self.client.force_login(self.author)
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(reverse("books:studio", args=[self.book.pk]))
        self.assertRedirects(
            response, reverse("books:studio_chapter", args=[self.book.pk, self.chapters[-1].pk]),
            fetch_redirect_response=False,
        )
        chapter_queries = [q["sql"] for q in queries if 'FROM "books_chapter"' in q["sql"]]
        self.assertEqual(len(chapter_queries), 1)
        self.assertIn("LIMIT 1", chapter_queries[0])
        for field in ("content", "published_content", "prompt", "title"):
            self.assertNotIn(f'"books_chapter"."{field}"', chapter_queries[0])
        self.assertFalse(any(q["sql"].startswith('UPDATE "books_chapter"') for q in queries))

    def test_studio_reuses_presets_and_only_reads_current_body(self):
        self.client.force_login(self.author)
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(
                reverse("books:studio_chapter", args=[self.book.pk, self.chapters[0].pk]),
            )
        self.assertEqual(response.status_code, 200)
        # 沒有過期的生成作業時，開啟工作台不必取得章節寫入權。
        self.assertFalse(any(q["sql"].startswith('UPDATE "books_chapter"') for q in queries))
        preset_queries = [q["sql"] for q in queries if 'FROM "books_promptpresetfield"' in q["sql"]]
        # 角色、物件各一份，加上沒有細項的本章；全局已有作者填寫的細項。
        self.assertEqual(len(preset_queries), 3)
        # 章節清單的「待發布」比對在資料庫完成（出現在 CASE 條件），只有目前章節真的讀取正文欄位。
        body_queries = [q["sql"] for q in queries if re.search(r'"books_chapter"\."content"(?:,| FROM)', q["sql"])]
        self.assertEqual(len(body_queries), 1)
        self.assertIn(f'"books_chapter"."id" = {self.chapters[0].pk}', body_queries[0])
        self.assertIn('"books_chapter"."prompt"', body_queries[0])
        for row in response.context["chapters"]:
            if row.pk != self.chapters[0].pk:
                self.assertTrue({"content", "published_content", "prompt"} <= row.get_deferred_fields())

    def test_studio_reuses_labels_and_the_loaded_story_snapshot(self):
        self.book.default_model = self.model
        self.book.save(update_fields=["default_model"])
        self.client.force_login(self.author)
        url = reverse("books:studio_chapter", args=[self.book.pk, self.chapters[0].pk])
        with patch.object(SiteText, "all_texts", wraps=SiteText.all_texts) as texts, CaptureQueriesContext(connection) as sql:
            page = self.client.get(url)
        self.assertLessEqual(texts.call_count, 5)
        self.assertEqual(sum('FROM "books_llmmodel"' in q["sql"] for q in sql), 1)
        self.assertEqual(page.context["selected_model"], self.model)
        cfg = page.context["studio_cfg"]
        self.assertEqual(cfg["ideaStoryVersion"], idea_story_version(page.context["book"]))
        self.assertEqual(cfg["chapters"][0]["url"], url)
        self.assertEqual(cfg["chapterDisplayNo"], self.chapters[0].display_no)
        for chapter in page.context["chapters"]:
            self.assertEqual(chapter.pick_label, f"{chapter.display_no}〈{chapter.title}〉")

    def test_explicit_empty_presets_do_not_query_or_reintroduce_defaults(self):
        with self.assertNumQueries(0):
            self.assertEqual(prompt_rows([], PromptPresetField.Scope.CHARACTER, presets=[]), [])

    def test_shelf_and_studio_queries_stay_constant_as_books_and_empty_settings_grow(self):
        self.client.force_login(self.author)
        urls = [
            reverse("books:shelf"), reverse("books:my_books"),
            reverse("books:studio_chapter", args=[self.book.pk, self.chapters[0].pk]),
        ]

        def query_count(url):
            with CaptureQueriesContext(connection) as queries:
                response = self.client.get(url)
            self.assertEqual(response.status_code, 200)
            return len(queries)

        # 先暖好文案／站台設定快取，量測作品數 2 → 12、空白角色／物件各 5 → 15。
        for url in urls:
            self.client.get(url)
        before = [query_count(url) for url in urls]
        for index in range(10):
            book = Book.objects.create(owner=self.author, title=f"新增作品 {index}", is_public=True)
            Chapter.objects.create(book=book, status=Chapter.Status.DONE, word_count=50)
            Character.objects.create(book=self.book, name=f"新增角色 {index}")
            Prop.objects.create(book=self.book, name=f"新增物件 {index}")
        self.assertEqual([query_count(url) for url in urls], before)

    def test_chat_and_prompt_reference_context_never_query_chapter_content(self):
        with self.assertNumQueries(7), CaptureQueriesContext(connection) as queries:
            chat = book_chat_context(self.book)
        self.assertIn("角色設定（共 5 位）", chat)
        self.assertIn("物件設定（共 5 個）", chat)
        self.assertIn("共 4 章，已生成 2 章", chat)
        self.assertIn("作者的設定", chat)
        self.assertIn("設定 4", chat)
        self.assertNotIn("正文 1", chat)
        self.assertTrue(all(not re.search(r'"(?:published_)?content"', q["sql"]) for q in queries))
        with self.assertNumQueries(2), CaptureQueriesContext(connection) as queries:
            outline = chapters_context(self.book, exclude=self.chapters[1])
        self.assertIn("（目前這一章）", outline)
        self.assertNotIn("設定 2", outline)
        self.assertIn("〔前面〕第一章", outline)
        self.assertIn("〔後面〕第三章", outline)
        self.assertTrue(all(not re.search(r'"(?:published_)?content"', q["sql"]) for q in queries))

    def test_generation_keeps_exact_previous_tail_and_only_loads_its_body(self):
        self.book.characters.get(name="角色 0").chapters.add(self.chapters[3])
        self.book.props.get(name="物件 0").chapters.add(self.chapters[3])
        with CaptureQueriesContext(connection) as queries:
            context = book_context(self.book, self.chapters[3])
        self.assertIn("已完成章節：第一章〈章名 1〉、第三章〈章名 3〉", context)
        self.assertTrue(context.endswith(self.chapters[2].content.strip()[-1500:]))
        self.assertIn("角色 0", context)
        self.assertIn("物件 0", context)
        self.assertNotIn("角色 1", context)
        self.assertNotIn("物件 1", context)
        body_queries = [q["sql"] for q in queries
                        if '"books_chapter"."content"' in q["sql"].split(" FROM ", 1)[0]]
        self.assertEqual(len(body_queries), 1)
        self.assertIn(f'"books_chapter"."id" = {self.chapters[2].pk}', body_queries[0])


class LongBookQueryTests(TestCase):
    """章節、角色與物件變多時，查詢次數不變。

    從 book.chapters 這類關聯只取部分欄位卻漏掉外鍵時，Django 會替每一列各補查一次；
    結果完全正確，只是章節越多越慢，所以要用數量不同的作品比對才看得出來。
    """

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.author = get_user_model().objects.create_superuser("long-author", birth_date="1980-01-01")
        self.client.force_login(self.author)
        self.book = Book.objects.create(owner=self.author, title="長篇作品")
        self.grow(2)

    def grow(self, count):
        start = self.book.chapters.count() + 1
        for number in range(start, start + count):
            chapter = Chapter.objects.create(
                book=self.book, order=number, title=f"第 {number} 回", content=f"正文 {number}",
                status=Chapter.Status.DONE, word_count=3,
            )
            character = Character.objects.create(
                book=self.book, name=f"角色 {number}", ai_notes="【第一章〈第 1 回〉】\n已經登場。",
            )
            prop = Prop.objects.create(book=self.book, name=f"物件 {number}")
            for row in (chapter, character, prop):
                row.prompt_details.create(label="設定", value="內容")
            character.chapters.add(chapter)
            prop.chapters.add(chapter)
            self.book.style_samples.create(title=f"範文 {number}", content=f"範文內容 {number}")

    def reorder(self):
        ids = list(self.book.chapters.order_by("-order").values_list("pk", flat=True))
        return self.client.put(
            reverse("api:chapter_order", args=[self.book.pk]), json.dumps({"ids": ids}),
            content_type="application/json",
        )

    def test_queries_stay_constant_as_chapters_characters_and_props_grow(self):
        def last_chapter():
            return self.book.chapters.order_by("order").last()

        pages = {
            "工作台": lambda: self.client.get(
                reverse("books:studio_chapter", args=[self.book.pk, self.book.chapters.first().pk]),
            ),
            "續寫入口": lambda: self.client.get(reverse("books:studio", args=[self.book.pk])),
            "匯出": lambda: self.client.get(reverse("books:export_book", args=[self.book.pk])),
            "調整章節順序": self.reorder,
            "後台作品頁": lambda: self.client.get(reverse("admin:books_book_change", args=[self.book.pk])),
        }
        services = {
            "複製作品": lambda: duplicate_book(self.book),
            "章節生成脈絡": lambda: book_context(self.book, last_chapter()),
            "參考範文": lambda: style_sample_context(self.book),
        }

        def measure():
            counts = {}
            for name, run in (pages | services).items():
                run()   # 先暖好文案與站台設定，只比較資料量造成的差異
                with CaptureQueriesContext(connection) as queries:
                    result = run()
                if name in pages:
                    self.assertIn(result.status_code, (200, 302), name)
                counts[name] = len(queries)
            return counts

        before = measure()
        self.grow(3)
        self.assertEqual(measure(), before)

    def test_admin_book_page_lists_parts_without_loading_long_text(self):
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(reverse("admin:books_book_change", args=[self.book.pk]))
        self.assertContains(response, "長篇作品・第一章〈第 1 回〉")
        self.assertContains(response, "角色 2")
        self.assertContains(response, "物件 2")
        for query in queries:
            self.assertNotRegex(query["sql"], r'"books_chapter"\."(?:published_)?content"')
            self.assertNotRegex(query["sql"], r'"books_(?:character|prop)"\."profile"')
