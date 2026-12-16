"""競品功能正式入口、可編輯文案與探索 SEO／返回路徑整合。"""
from importlib import import_module
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from books.testing import publish_chapters
from core.catalog_defaults import CATALOG_SITE_TEXTS
from core.follow_defaults import DEFAULT_FOLLOW_SITE_TEXTS
from core.list_defaults import LIST_SITE_TEXTS
from core.models import SiteText

from .catalog_models import BookTag, BookTagLink
from .list_models import ReadingList, ReadingListItem
from .models import Book, Chapter
from .views import _reader_return_url


class EngagementIntegrationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.author = get_user_model().objects.create_user(username="engagement-author", birth_date="1990-01-01")
        cls.reader = get_user_model().objects.create_user(username="engagement-reader", birth_date="1990-01-01")
        cls.book = Book.objects.create(owner=cls.author, title="功能串接作品", is_public=True)
        cls.chapter = publish_chapters(Chapter.objects.create(book=cls.book, status=Chapter.Status.DONE, content="正文內容"))
        cls.tag = BookTag.objects.create(name="串接標籤")
        BookTagLink.objects.create(book=cls.book, tag=cls.tag)
        cls.list = ReadingList.objects.create(user=cls.reader, title="串接書單", is_public=True)
        ReadingListItem.objects.create(reading_list=cls.list, book=cls.book)

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_publication_and_reader_offer_author_and_tag_discovery(self):
        response = self.client.get(reverse("books:book_detail", args=[self.book.pk]))
        self.assertContains(response, reverse("books:author_detail", args=[self.author.pk]))
        self.assertContains(response, "#" + self.tag.name)
        response = self.client.get(reverse("books:reader", args=[self.book.pk]))
        self.assertContains(response, reverse("books:author_detail", args=[self.author.pk]))
        self.client.force_login(self.author)
        response = self.client.get(reverse("books:studio", args=[self.book.pk]))
        if response.status_code == 302:
            response = self.client.get(response.url)
        self.assertContains(response, reverse("books:book_tags", args=[self.book.pk]))

    def test_member_navigation_has_complete_reading_and_creator_entry_points(self):
        self.client.force_login(self.reader)
        response = self.client.get(reverse("books:reading_library"))
        for name in ["book_updates", "following_authors", "reading_lists", "my_books"]:
            self.assertContains(response, reverse("books:" + name))

    def test_tag_filters_have_real_canonical_and_are_not_indexed_as_unfiltered_shelf(self):
        url = reverse("books:shelf")
        response = self.client.get(url, {"tag": self.tag.name, "exclude_tag": "排除標籤"})
        seo = response.wsgi_request._seo_context
        query = parse_qs(urlsplit(seo["canonical"]).query)
        self.assertEqual(query["tag"], [self.tag.name])
        self.assertEqual(query["exclude_tag"], ["排除標籤"])
        self.assertFalse(seo["indexable"])
        self.assertIn("noindex", response.headers["X-Robots-Tag"])

    def test_new_reading_entry_points_preserve_return_flow_and_reject_external_links(self):
        for url in [reverse("books:book_updates") + "?tab=all",
                    reverse("books:reading_list", args=[self.list.pk]),
                    reverse("books:author_detail", args=[self.author.pk])]:
            self.assertEqual(_reader_return_url(url), url)
            response = self.client.get(reverse("books:reader", args=[self.book.pk]), {"return_to": url})
            self.assertEqual(response.context["reader_return_url"], url)
        for url in ["//attacker.example/books/", "/admin/", "/my/reading-lists/1/delete/", "/books/\n", "/books/#fragment"]:
            self.assertEqual(_reader_return_url(url), "")

    def test_new_text_migration_seeds_all_keys_without_overwriting_custom_text(self):
        dictionaries = [CATALOG_SITE_TEXTS, DEFAULT_FOLLOW_SITE_TEXTS, LIST_SITE_TEXTS]
        expected = {key: value for values in dictionaries for key, value in values.items()}
        rows = {row.key: row for row in SiteText.objects.filter(key__in=expected)}
        self.assertEqual(set(rows), set(expected))
        for key, (description, value) in expected.items():
            self.assertEqual((rows[key].description, rows[key].text), (description, value))
        SiteText.objects.filter(key="lists.title").update(text="我的自訂書單文案")
        migration = import_module("core.migrations.0057_reader_engagement_texts")
        from django.db import connection
        migration.seed_texts(apps, SimpleNamespace(connection=connection))
        self.assertEqual(SiteText.objects.get(key="lists.title").text, "我的自訂書單文案")
