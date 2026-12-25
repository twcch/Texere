"""閱讀外觀與章末跳章維持完成章次、作者返回路徑及發布版本邊界。"""
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.template.loader import render_to_string
from django.test import TestCase
from django.urls import reverse

from books.testing import publish_chapters
from core.models import SiteText

from .models import Book, Chapter


class ChapterJumpMarkup(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.in_jump = False
        self.options = []
        self.links = []
        self.return_link = ""
        self.return_url = ""
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if "data-reading-return-url" in values:
            self.return_url = values["data-reading-return-url"]
        if tag == "a" and "href" in values:
            self.links.append(values["href"])
            if "reading-back" in values.get("class", "").split():
                self.return_link = values["href"]
        if tag == "select":
            self.in_jump = "data-reader-jump-select" in values
        if tag == "option" and self.in_jump:
            self.options.append((values["value"], "selected" in values))

    def handle_endtag(self, tag):
        if tag == "select":
            self.in_jump = False


class ReaderInterfaceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.author = get_user_model().objects.create_user(
            birth_date="1990-01-01", username="reader-interface-author",
        )
        cls.reader = get_user_model().objects.create_user(
            birth_date="1990-01-01", username="reader-interface-reader",
        )
        cls.book = Book.objects.create(owner=cls.author, title="閱讀介面", is_public=True)
        cls.first = publish_chapters(Chapter.objects.create(
            book=cls.book, order=1, title="第一章", content="第一章公開內容",
            status=Chapter.Status.DONE,
        ))
        cls.draft = Chapter.objects.create(
            book=cls.book, order=2, title="不可出現在章末選單的草稿", content="草稿機密",
        )
        cls.last = publish_chapters(Chapter.objects.create(
            book=cls.book, order=3, title="第二章", content="第二章公開內容",
            status=Chapter.Status.DONE,
        ))

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_settings_use_one_font_controller_and_customizable_labels(self):
        SiteText.objects.update_or_create(
            key="reader.settings_title", defaults={"text": "自訂閱讀外觀", "description": "閱讀設定"},
        )
        response = self.client.get(reverse("books:reader", args=[self.book.pk]))
        self.assertContains(response, "自訂閱讀外觀")
        self.assertContains(response, "js/reader-settings.js")
        self.assertContains(response, "data-reader-settings-controls")
        self.assertContains(response, 'aria-controls="reader-settings-panel"')
        self.assertContains(response, 'data-reader-preference="line"')
        self.assertNotContains(response, "data-reading-controls")
        self.assertNotContains(response, "data-reading-size")

    def test_jump_options_follow_completed_chapter_order_and_preserve_only_author_return_path(self):
        for user in (None, self.reader, self.author):
            if user:
                self.client.force_login(user)
            else:
                self.client.logout()
            response = self.client.get(
                reverse("books:reader_chapter", args=[self.book.pk, 2]), {"from": "mine"},
            )
            suffix = "?from=mine" if user == self.author else ""
            self.assertEqual(ChapterJumpMarkup(response.content.decode()).options, [
                (reverse("books:reader_chapter", args=[self.book.pk, 1]) + suffix, False),
                (reverse("books:reader_chapter", args=[self.book.pk, 2]) + suffix, True),
            ])
            self.assertNotContains(response, self.draft.title)
            self.assertNotContains(response, self.draft.content)

    def test_settings_and_jump_do_not_expose_unpublished_draft_text(self):
        secret = "NEW_READER_UI_MUST_NOT_EXPOSE_SECRET"
        Chapter.objects.filter(pk=self.first.pk).update(
            title="未發布章名" + secret, content="頭" * 1000 + secret + "尾" * 1000,
        )
        for user in (None, self.reader, self.author):
            if user:
                self.client.force_login(user)
            response = self.client.get(reverse("books:reader", args=[self.book.pk]))
            self.assertContains(response, "data-reader-settings-controls")
            self.assertContains(response, "data-reader-jump-select")
            self.assertContains(response, self.first.content)
            self.assertNotContains(response, secret)

    def test_empty_book_has_no_inoperative_appearance_or_jump_controls(self):
        Chapter.objects.filter(book=self.book).delete()
        response = self.client.get(reverse("books:reader", args=[self.book.pk]))
        self.assertContains(response, 'data-reading-current=""')
        self.assertNotContains(response, "data-reader-settings-controls")
        self.assertNotContains(response, "data-reader-jump-select")
        self.assertNotContains(response, 'id="reader-settings-panel"')

    def test_collection_return_url_is_validated_and_preserved_across_chapters(self):
        for source in (reverse("books:shelf") + "?q=星河&state=serial&page=2", reverse("books:reading_library") + "?tab=recent&page=3"):
            response = self.client.get(reverse("books:reader", args=[self.book.pk]), {"return_to": source})
            self.assertEqual(response.context["reader_return_url"], source)
            markup = ChapterJumpMarkup(response.content.decode())
            self.assertEqual(markup.return_link, source)
            for target, _ in markup.options:
                self.assertEqual(parse_qs(urlsplit(target).query), {"return_to": [source]})
        self.assertContains(response, "返回閱讀書櫃")

    def test_collection_return_rejects_external_urls_unrelated_pages_and_control_characters(self):
        for source in ("https://evil.example/books/", "//evil.example/books/", "/\\evil.example/books/",
                       "/books/\n?bad=1", "/admin/", "/login/", "/books/#fragment", "/books/?q=" + "x" * 2000):
            response = self.client.get(reverse("books:reader", args=[self.book.pk]), {"return_to": source})
            self.assertEqual(response.context["reader_return_url"], "", source)
            self.assertEqual(ChapterJumpMarkup(response.content.decode()).return_link, reverse("books:shelf"))

    def test_validated_return_context_survives_all_chapter_navigation_without_changing_author_return(self):
        self.client.force_login(self.author)
        response = self.client.get(reverse("books:reader", args=[self.book.pk]))
        context = {key: response.context[key] for key in (
            "book", "chapter", "chapters", "current", "reading_progress_url",
            "reading_sync_enabled", "is_bookmarked",
        )}
        return_url = reverse("books:shelf") + "?q=星河&genre=冒險&page=2&state=finished"
        for from_mine in (False, True):
            context.update(
                from_mine=from_mine, reader_return_url=return_url, reader_return_label="返回原清單",
            )
            markup = ChapterJumpMarkup(render_to_string("reader.html", context, request=response.wsgi_request))
            self.assertEqual(markup.return_url, return_url)
            self.assertEqual(markup.return_link, reverse("books:my_books") if from_mine else return_url)
            expected = {"return_to": [return_url]}
            if from_mine:
                expected["from"] = ["mine"]
            chapter_prefix = reverse("books:reader", args=[self.book.pk])
            # 作品介紹共用 /books/<id>/ 前綴，但不屬於攜帶書櫃來源的跳章導航。
            chapter_links = [link for link in markup.links if (
                urlsplit(link).path == chapter_prefix
                or urlsplit(link).path.startswith(chapter_prefix + "chapters/")
            )]
            overview_links = [link for link in markup.links if urlsplit(link).path == reverse("books:book_detail", args=[self.book.pk])]
            self.assertEqual(len(overview_links), 1)
            self.assertEqual(parse_qs(urlsplit(overview_links[0]).query), {"return_to": [return_url]})
            self.assertGreaterEqual(len(chapter_links), 3)   # 目錄逐章一個，加上前後章
            for link in chapter_links + [value for value, _ in markup.options]:
                self.assertEqual(parse_qs(urlsplit(link).query), expected)
