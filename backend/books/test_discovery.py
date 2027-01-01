"""作品探索的排序、狀態篩選、年齡權限與有界查詢。"""
from datetime import timedelta
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from books.testing import publish_chapters

from .catalog_models import BookTag, BookTagLink
from .models import Book, Chapter, Genre


class DiscoveryLinkParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.filters = []
        self.nav_inputs = {}
        self.in_nav_search = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form":
            self.in_nav_search = attrs.get("class") == "nav-search"
        if tag == "input" and self.in_nav_search and attrs.get("name"):
            self.nav_inputs[attrs["name"]] = attrs.get("value", "")
        if tag == "a" and attrs.get("class") == "discovery-filter-token":
            self.filters.append(attrs)

    def handle_endtag(self, tag):
        if tag == "form":
            self.in_nav_search = False


class DiscoveryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.author = get_user_model().objects.create_user(
            username="discovery-author", pen_name="山海筆記", birth_date="1990-01-01",
        )
        cls.genre = Genre.objects.create(name="探索奇幻")
        cls.serial = Book.objects.create(
            owner=cls.author, title="海上旅程", genre=cls.genre, blurb="渡海的故事", is_public=True,
        )
        publish_chapters(Chapter.objects.create(book=cls.serial, status=Chapter.Status.DONE, content="公開連載章"))
        cls.finished = Book.objects.create(
            owner=cls.author, title="長篇完稿", genre=cls.genre, is_public=True, is_finished=True,
        )
        cls.long_chapter = publish_chapters(Chapter.objects.create(
            book=cls.finished, title="長篇章", status=Chapter.Status.DONE,
            word_count=10000, content="LONG_DISCOVERY_SECRET",
        ))
        cls.newest = Book.objects.create(owner=cls.author, title="未分類短篇", is_public=True)
        publish_chapters(Chapter.objects.create(book=cls.newest, status=Chapter.Status.DONE))
        cls.draft_only = Book.objects.create(owner=cls.author, title="尚無發布正文", is_public=True)
        Chapter.objects.create(book=cls.draft_only, word_count=200000)
        cls.private = Book.objects.create(owner=cls.author, title="PRIVATE_DISCOVERY_SECRET")
        restricted = Genre.objects.create(name="受限探索", is_age_restricted=True)
        cls.restricted = Book.objects.create(
            owner=cls.author, genre=restricted, title="RESTRICTED_DISCOVERY_SECRET", is_public=True,
        )
        publish_chapters(Chapter.objects.create(book=cls.restricted, status=Chapter.Status.DONE, content="限制章"))

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.url = reverse("books:shelf")

    def ids(self, **filters):
        response = self.client.get(self.url, filters)
        self.assertEqual(response.status_code, 200)
        return [book.pk for book in response.context["books"]]

    def test_state_filter_composes_with_genre_and_query(self):
        self.assertEqual(self.ids(state="finished", genre=self.genre.name, q="長篇"), [self.finished.pk])
        self.assertEqual(self.ids(state="serial", genre=self.genre.name), [self.serial.pk])
        self.assertEqual(self.ids(state="finished", q="海上"), [])
        serial = self.ids(state="serial")
        self.assertEqual(set(serial), {self.serial.pk, self.newest.pk})
        self.assertNotIn(self.draft_only.pk, serial)
        self.assertEqual(self.ids(state="finished"), [self.finished.pk])

    def test_search_matches_the_public_author_name(self):
        self.assertEqual(set(self.ids(q="山海筆記")), {self.serial.pk, self.finished.pk, self.newest.pk})
        # 有筆名時不以帳號搜尋，避免與實際公開作者名稱不一致。
        self.assertEqual(self.ids(q="discovery-author"), [])
        self.author.pen_name = ""
        self.author.save(update_fields=["pen_name"])
        self.assertIn(self.serial.pk, self.ids(q="discovery-author"))

    def test_short_terms_match_across_genre_author_title_blurb_and_tags(self):
        for tag in ("冒險", "冒險小說"):
            BookTagLink.objects.create(book=self.serial, tag=BookTag.objects.create(name=tag))
        self.assertEqual(self.ids(q="旅"), [self.serial.pk])
        self.assertEqual(self.ids(q="奇幻　山海 渡海 冒"), [self.serial.pk])
        self.assertEqual(self.ids(q="冒 旅"), [self.serial.pk])
        self.assertFalse(self.ids(q="冒 完稿"))
        self.assertFalse(self.ids(q="公開連載章"))

    def test_relevance_prioritizes_exact_title_and_respects_explicit_sort(self):
        for name in ("海", "海上旅程續篇"):
            book = Book.objects.create(owner=self.author, title=name, is_public=True)
            publish_chapters(Chapter.objects.create(book=book, status=Chapter.Status.DONE))
        self.assertEqual(self.ids(q="海上旅程")[0], self.serial.pk)
        self.assertEqual(self.ids(q="海", sort="newest")[0], book.pk)
        response = self.client.get(self.url, {"q": "海"})
        self.assertEqual(response.context["current_sort"], "relevance")
        self.assertContains(response, "最相關")
        self.assertContains(response, "data-shelf-layout")
        self.assertEqual(self.client.get(self.url, {"sort": "relevance"}).context["current_sort"], "updated")

    def test_updated_sort_includes_new_chapter_edits_and_length_ignores_drafts(self):
        old = timezone.now() - timedelta(days=5)
        Book.objects.all().update(updated_at=old)
        Chapter.objects.filter(pk=self.long_chapter.pk).update(updated_at=old, published_at=old)
        publish_chapters(Chapter.objects.create(book=self.serial, order=2, status=Chapter.Status.DONE, word_count=50))
        self.assertEqual(self.ids(sort="updated")[0], self.serial.pk)
        self.assertEqual(self.ids(sort="length")[0], self.finished.pk)
        self.assertEqual(self.ids(sort="newest")[0], self.newest.pk)

    def test_private_and_restricted_books_never_appear_in_anonymous_filters(self):
        for filters in ({}, {"q": "SECRET"}, {"sort": "length"}, {"state": "serial"}):
            response = self.client.get(self.url, filters)
            self.assertNotContains(response, self.private.title)
            self.assertNotContains(response, self.restricted.title)
            self.assertNotContains(response, self.long_chapter.content)
        self.client.force_login(self.author)
        self.assertNotIn(self.private.pk, self.ids())
        self.assertIn(self.restricted.pk, self.ids())
        self.author.birth_date = timezone.localdate().replace(year=timezone.localdate().year - 19)
        self.author.save(update_fields=["birth_date"])
        self.assertNotIn(self.restricted.pk, self.ids())

    def test_unknown_options_are_normalized_and_large_pages_are_bounded(self):
        for index in range(25):
            book = Book.objects.create(owner=self.author, title=f"分頁 {index}", is_public=True)
            publish_chapters(Chapter.objects.create(book=book, status=Chapter.Status.DONE, content="分頁正文"))
        response = self.client.get(self.url, {"sort": "owner__password", "state": "bad", "page": "bad"})
        self.assertEqual(response.context["current_sort"], "updated")
        self.assertEqual(response.context["current_state"], "")
        self.assertEqual(len(response.context["books"]), 12)
        self.assertEqual(response.context["page_obj"].paginator.count, 28)
        second = self.client.get(self.url, {"page": 2})
        self.assertFalse(set(book.pk for book in response.context["books"]) & set(book.pk for book in second.context["books"]))
        last = self.client.get(self.url, {"page": "9" * 5000})
        self.assertEqual(last.context["page_obj"].number, 1)

    def test_filter_links_keep_state_sort_and_encoded_search(self):
        response = self.client.get(self.url, {"q": "山海筆記", "state": "finished", "sort": "length"})
        self.assertContains(response, "state=finished&amp;sort=length")
        self.assertEqual(response.context["pagination_query"], "q=%E5%B1%B1%E6%B5%B7%E7%AD%86%E8%A8%98&state=finished&sort=length")

    def test_each_applied_filter_can_be_removed_without_losing_the_other_filters(self):
        filters = {"q": "山海筆記", "genre": self.genre.name, "state": "finished", "sort": "length"}
        response = self.client.get(self.url, {**filters, "page": "2"})
        parser = DiscoveryLinkParser()
        parser.feed(response.content.decode())
        self.assertEqual(len(parser.filters), 3)
        for link, removed in zip(parser.filters, ("q", "genre", "state"), strict=True):
            params = parse_qs(urlsplit(link["href"]).query)
            self.assertEqual(params, {key: [value] for key, value in filters.items() if key != removed})
            self.assertIn("篩選", link["aria-label"])
        self.assertEqual(parser.nav_inputs, filters)

    def test_filter_labels_are_escaped_in_visible_text_and_accessible_names(self):
        query = '\"><script>alert(1)</script>&'
        response = self.client.get(self.url, {"q": query})
        parser = DiscoveryLinkParser()
        parser.feed(response.content.decode())
        self.assertEqual(len(parser.filters), 1)
        self.assertIn(query, parser.filters[0]["aria-label"])
        self.assertNotContains(response, "<script>alert(1)</script>")

    def test_query_count_stays_constant_across_multiple_pages_without_reading_content(self):
        self.client.get(self.url)

        def measure():
            with CaptureQueriesContext(connection) as queries:
                response = self.client.get(self.url)
                self.assertEqual(response.status_code, 200)
            for query in queries:
                self.assertNotIn('"books_chapter"."content"', query["sql"])
                self.assertNotIn('"books_book"."global_prompt"', query["sql"])
            return len(queries)

        count = measure()
        for index in range(32):
            book = Book.objects.create(owner=self.author, title=f"查詢分頁 {index}", is_public=True)
            publish_chapters(Chapter.objects.create(book=book, status=Chapter.Status.DONE, word_count=500))
        self.assertEqual(measure(), count)
