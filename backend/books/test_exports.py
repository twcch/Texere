"""作者稿件下載的內容、格式與權限邊界。"""
import re
from urllib.parse import unquote

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from books.testing import publish_chapters
from core.models import SiteText

from .models import Book, Chapter, Character


class ManuscriptExportTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.author = get_user_model().objects.create_user(birth_date="1990-01-01", username="export-author")
        cls.reader = get_user_model().objects.create_user(birth_date="1990-01-01", username="export-reader")
        cls.book = Book.objects.create(
            owner=cls.author, title="星河紀事", global_prompt="PRIVATE_GLOBAL_PROMPT", is_public=True,
        )
        # 建立順序故意不同於章次；包含已發布正文、保有片段的草稿及空章。
        cls.draft = Chapter.objects.create(
            book=cls.book, order=2, title="草稿章", content="尚未完稿的片段", prompt="PRIVATE_CHAPTER_PROMPT",
        )
        cls.chapter = publish_chapters(Chapter.objects.create(
            book=cls.book, order=1, title="第一章標題", status=Chapter.Status.DONE,
            content="  第一段保留前後空白  \n\n\n第二段\r\n末段\t",
        ))
        cls.empty = Chapter.objects.create(book=cls.book, order=3, title="空章")
        Character.objects.create(book=cls.book, name="PRIVATE_CHARACTER_NAME", profile="PRIVATE_PROFILE")

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.client.force_login(self.author)
        self.url = reverse("books:export_book", args=[self.book.pk])

    def test_txt_contains_all_current_chapters_in_order_without_private_settings(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        content = response.content.decode("utf-8")
        self.assertIn(self.chapter.content, content)
        self.assertIn("草稿章（草稿）", content)
        self.assertIn(self.draft.content, content)
        self.assertIn("本章尚無內文。", content)
        self.assertLess(content.index(self.chapter.title), content.index(self.draft.title))
        self.assertLess(content.index(self.draft.title), content.index(self.empty.title))
        for private in ("PRIVATE_GLOBAL_PROMPT", "PRIVATE_CHAPTER_PROMPT", "PRIVATE_CHARACTER_NAME", "PRIVATE_PROFILE"):
            self.assertNotIn(private, content)
        self.assertEqual(response["Content-Type"], "text/plain; charset=utf-8")
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")
        self.assertIn("星河紀事-稿件.txt", unquote(response["Content-Disposition"]))

    def test_markdown_keeps_text_as_text_including_html_links_and_heading_syntax(self):
        self.book.title = "<script>書名</script>\n# 假標題"
        self.book.save(update_fields=["title"])
        self.chapter.title = "[章名](https://example.com)"
        self.chapter.content = "<script>alert(1)</script>\n![圖](https://example.com/a)\n# 內文\n\n---\n&copy;"
        self.chapter.save(update_fields=["title", "content"])
        response = self.client.get(self.url, {"format": "md"})
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertTrue(content.startswith("# &lt;script&gt;書名&lt;/script&gt; \\# 假標題\n"))
        self.assertIn("\\[章名\\]\\(https://example\\.com\\)", content)
        self.assertIn("&lt;script&gt;alert\\(1\\)&lt;/script&gt;", content)
        self.assertIn("\\!\\[圖\\]", content)
        self.assertIn("\n\\# 內文\n\n\\-\\-\\-\n&amp;copy;", content)
        self.assertNotIn("<script>", content)
        self.assertEqual(response["Content-Type"], "text/markdown; charset=utf-8")

    def test_attachment_filename_removes_paths_controls_and_reserved_characters(self):
        self.book.title = '../危險\\檔名\r\n"/稿件:*?<>|\u202e'
        self.book.save(update_fields=["title"])
        response = self.client.get(self.url, {"format": "md"})
        disposition = unquote(response["Content-Disposition"])
        filename = disposition.split("''", 1)[1]
        self.assertTrue(filename.endswith("-稿件.md"))
        for unsafe in ('/', '\\', '\r', '\n', '"', ':', '*', '?', '<', '>', '|', '\u202e'):
            self.assertNotIn(unsafe, filename)
        self.assertFalse(filename.startswith("."))

    def test_draft_and_empty_labels_use_site_text(self):
        SiteText.objects.update_or_create(key="book.export_draft", defaults={"text": "待續"})
        SiteText.objects.update_or_create(key="book.export_empty", defaults={"text": "尚待撰寫"})
        response = self.client.get(self.url)
        self.assertContains(response, "草稿章（待續）")
        self.assertContains(response, "尚待撰寫")

    def test_generating_chapter_blocks_the_entire_download_without_leaking_content(self):
        self.draft.status = Chapter.Status.GENERATING
        self.draft.save(update_fields=["status"])
        for file_format in ("txt", "md"):
            response = self.client.get(self.url, {"format": file_format})
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.json()["error"]["code"], "generating")
            self.assertNotIn(self.chapter.content, response.content.decode())
            self.assertNotIn("Content-Disposition", response)
            self.assertIn("no-store", response["Cache-Control"])

    def test_unknown_formats_and_non_get_methods_do_not_produce_downloads(self):
        for file_format in ("html", "pdf", "TXT", "", "../md"):
            response = self.client.get(self.url, {"format": file_format})
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json()["error"]["code"], "invalid_format")
        for method in (self.client.post, self.client.put, self.client.delete, self.client.head):
            response = method(self.url)
            self.assertEqual(response.status_code, 405)
            self.assertIn("no-store", response["Cache-Control"])

    def test_anonymous_and_other_members_cannot_export_even_when_they_can_read_the_book(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)
        self.client.force_login(self.reader)
        # 讀者能讀完整發布正文，但稿件下載仍只限作者。
        self.assertContains(self.client.get(reverse("books:reader", args=[self.book.pk])), "第二段")
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 404)
        self.assertNotIn("Content-Disposition", response)
        self.book.is_public = False
        self.book.save(update_fields=["is_public"])
        self.assertEqual(self.client.get(self.url).status_code, 404)

    def test_empty_private_book_exports_without_creating_a_chapter(self):
        book = Book.objects.create(owner=self.author, title="空白私人作品")
        response = self.client.get(reverse("books:export_book", args=[book.pk]), {"format": "md"})
        self.assertEqual(response.content.decode(), "# 空白私人作品\n")
        self.assertFalse(book.chapters.exists())

    def test_studio_exposes_the_owner_download_form_and_formats(self):
        response = self.client.get(reverse("books:studio_chapter", args=[self.book.pk, self.chapter.pk]))
        self.assertContains(response, f'action="{self.url}"')
        self.assertContains(response, "data-book-export")
        # 匯出面板由共用的 book-export.js 處理，studio.js 之後才掛上存檔與生成檢查。
        html = response.content.decode()
        self.assertLess(html.index("/js/book-export.js"), html.index("/js/studio.js"))
        # 匯出稿件在「瀏覽全文」分頁、目錄上方，不在頂列。
        start = html.index('class="workspace-topbar"')
        self.assertNotIn("data-book-export", html[start:html.index("</header>", start)])
        block = re.search(r'<section class="workspace-book-export" data-tab-panel="book"[^>]*>', html)
        self.assertIsNotNone(block)
        self.assertLess(block.start(), html.index("data-book-export"))
        self.assertLess(html.index("data-book-export"), html.index('<aside class="workspace-list" data-tab-panel="book"'))
        self.assertContains(response, 'id="workspace-save-status"')
        self.assertContains(response, 'value="txt"')
        self.assertContains(response, 'value="md"')
