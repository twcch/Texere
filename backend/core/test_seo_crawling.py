"""搜尋爬取契約：canonical、公開範圍、真實時間及固定查詢量。"""
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from urllib.parse import urlencode
from xml.etree import ElementTree

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test import RequestFactory, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from books.models import Book, Chapter, Genre
from books.testing import publish_chapters

from . import seo_crawling

NS = {"s": seo_crawling.SITEMAP_NAMESPACE}


def _xml(response):
    return ElementTree.fromstring(response.content)


def _locations(response):
    return [element.text for element in _xml(response).findall(".//s:loc", NS)]


@override_settings(TEXERE_PUBLIC_BASE_URL="https://stories.example", TEXERE_SEO_INDEXING_ENABLED=True)
class SeoCrawlingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.author = get_user_model().objects.create_user("seo-crawl-author", birth_date="1990-01-01")
        cls.book = Book.objects.create(owner=cls.author, title="公開連載作品", is_public=True)
        cls.first = publish_chapters(Chapter.objects.create(book=cls.book, order=2, status=Chapter.Status.DONE, content="公開第一章"))
        Chapter.objects.create(book=cls.book, order=8, status=Chapter.Status.DRAFT, content="草稿不公開")
        # 付費章節退役後，每一章發布的正文都是一般公開章節，都要進 sitemap。
        cls.second = publish_chapters(Chapter.objects.create(
            book=cls.book, order=11, status=Chapter.Status.DONE, content="公開第二章",
        ))
        cls.third = publish_chapters(Chapter.objects.create(book=cls.book, order=19, status=Chapter.Status.DONE, content="公開第三章"))
        publish_chapters(Chapter.objects.create(book=cls.book, order=21, status=Chapter.Status.DONE, content=" \n\t "))
        cls.other = Book.objects.create(owner=cls.author, title="另一部公開作品", is_public=True)
        publish_chapters(Chapter.objects.create(book=cls.other, status=Chapter.Status.DONE, content="另一部作品的公開正文"))
        cls.private = Book.objects.create(owner=cls.author, title="私人作品")
        publish_chapters(Chapter.objects.create(book=cls.private, status=Chapter.Status.DONE, content="私人正文"))
        cls.restricted_genre = Genre.objects.create(name="SEO 年齡限定", is_age_restricted=True)
        cls.restricted = Book.objects.create(
            owner=cls.author, title="限制級作品", is_public=True, genre=cls.restricted_genre,
        )
        publish_chapters(Chapter.objects.create(book=cls.restricted, status=Chapter.Status.DONE, content="限制級正文"))
        cls.empty = Book.objects.create(owner=cls.author, title="未完成作品", is_public=True)
        Chapter.objects.create(book=cls.empty, status=Chapter.Status.GENERATING, content="尚未完成")

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.factory = RequestFactory()

    def _request(self, path="/sitemap.xml", **extra):
        return self.factory.get(path, **extra)

    def _section(self, name, query=""):
        return seo_crawling.sitemap_section(self._request(f"/sitemap-{name}.xml{query}"), name)

    def test_robots_advertises_canonical_sitemap_without_blocking_noindex_html(self):
        response = self.client.get(reverse("seo:robots_txt"))
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn("User-agent: *\n", content)
        self.assertIn("Disallow: /api/\n", content)
        self.assertIn("Disallow: /admin/\n", content)
        self.assertIn("Allow: /static/\n", content)
        self.assertIn("Sitemap: https://stories.example/sitemap.xml\n", content)
        for path in ("/my/", "/accounts/", "/books/"):
            self.assertNotIn("Disallow: " + path, content)
        self.assertNotIn("Disallow: /\n", content)

    @override_settings(TEXERE_PUBLIC_BASE_URL="", TEXERE_SEO_INDEXING_ENABLED=True)
    def test_local_development_disallows_crawling_but_keeps_xml_available(self):
        robots = seo_crawling.robots_txt(self._request("/robots.txt", HTTP_HOST="localhost:8000"))
        self.assertEqual(robots.content.decode(), "User-agent: *\nDisallow: /\n")
        response = seo_crawling.sitemap_index(self._request(HTTP_HOST="localhost:8000"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["X-Robots-Tag"], "noindex")
        self.assertTrue(all(url.startswith("http://localhost:8000/") for url in _locations(response)))

    @override_settings(TEXERE_SEO_INDEXING_ENABLED=False)
    def test_explicit_indexing_disable_does_not_publish_sitemap_in_robots(self):
        response = self.client.get(reverse("seo:robots_txt"))
        self.assertEqual(response.content.decode(), "User-agent: *\nDisallow: /\n")

    def test_index_lists_each_nonempty_section_with_absolute_configured_origin(self):
        response = self.client.get(reverse("seo:sitemap_index"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/xml; charset=utf-8")
        self.assertEqual(_xml(response).tag, "{" + seo_crawling.SITEMAP_NAMESPACE + "}sitemapindex")
        self.assertEqual(_locations(response), [
            "https://stories.example/sitemap-static.xml", "https://stories.example/sitemap-books.xml",
            "https://stories.example/sitemap-chapters.xml",
        ])

    def test_book_sitemap_contains_public_overviews_and_excludes_private_age_and_drafts(self):
        urls = _locations(self._section("books"))
        self.assertEqual(urls, [
            f"https://stories.example/books/{self.book.pk}/overview/",
            f"https://stories.example/books/{self.other.pk}/overview/",
        ])

    def test_chapter_sitemap_lists_every_published_chapter_and_excludes_drafts_blank_private_and_age(self):
        # 草稿、生成中、空白正文，以及私人與限制級作品的章節都不能出現。
        urls = _locations(self._section("chapters"))
        self.assertEqual(urls, [
            f"https://stories.example/books/{self.book.pk}/chapters/1/",
            f"https://stories.example/books/{self.book.pk}/chapters/2/",
            f"https://stories.example/books/{self.book.pk}/chapters/3/",
            f"https://stories.example/books/{self.other.pk}/chapters/1/",
        ])
        # 第三章位於 raw order=19，前面還有未發布的草稿（order=8）；序號只算已發布章節，必須指向讀者序號 3。
        for number, chapter in ((2, self.second), (3, self.third)):
            with self.subTest(number=number):
                response = self.client.get(reverse("books:reader_chapter", args=[self.book.pk, number]))
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.context["chapter"].pk, chapter.pk)

    def test_lastmod_uses_actual_book_and_published_chapter_updates(self):
        baseline = datetime(2020, 2, 3, 4, 5, tzinfo=timezone.utc)
        newest = baseline + timedelta(days=4)
        Book.objects.filter(pk=self.book.pk).update(updated_at=baseline)
        # 只調整已發布的章節；替草稿補上 published_at 會讓它變成發布中的空章並佔用讀者序號。
        Chapter.objects.published().filter(book=self.book).update(updated_at=baseline, published_at=baseline)
        Chapter.objects.filter(pk=self.third.pk).update(updated_at=newest, published_at=newest)
        urls = _xml(self._section("books")).findall("s:url", NS)
        book_lastmod = next(
            row.find("s:lastmod", NS).text for row in urls
            if f"/books/{self.book.pk}/overview/" in row.find("s:loc", NS).text
        )
        self.assertEqual(datetime.fromisoformat(book_lastmod), newest)
        chapter_lastmods = {
            row.find("s:loc", NS).text: datetime.fromisoformat(row.find("s:lastmod", NS).text)
            for row in _xml(self._section("chapters")).findall("s:url", NS)
        }
        for number, expected in ((1, baseline), (2, baseline), (3, newest)):
            with self.subTest(number=number):
                self.assertEqual(chapter_lastmods[f"https://stories.example/books/{self.book.pk}/chapters/{number}/"], expected)
        static_urls = _xml(self._section("static")).findall("s:url", NS)
        for entry in static_urls:
            if entry.find("s:loc", NS).text in {
                "https://stories.example/", "https://stories.example/books/",
            }:
                self.assertIsNone(entry.find("s:lastmod", NS))

    def test_static_section_lists_only_public_home_and_shelf(self):
        urls = _locations(self._section("static"))
        self.assertEqual(urls, ["https://stories.example/", "https://stories.example/books/"])
        # Credit 禮包頁限登入，不能列入訪客 sitemap；金幣兌換的商品頁已移除。
        self.assertNotIn("https://stories.example" + reverse("books:support_packs"), urls)

    def test_genres_only_include_active_non_age_categories_with_public_catalog_content(self):
        genre = Genre.objects.create(name="冒險 & 成長")
        disabled = Genre.objects.create(name="SEO 停用分類", is_active=False)
        private_genre = Genre.objects.create(name="SEO 私人分類")
        Genre.objects.create(name="SEO 空分類")
        book = Book.objects.create(owner=self.author, title="公開書名與簡介", is_public=True, genre=genre, blurb="已有發布章節")
        publish_chapters(Chapter.objects.create(book=book, status=Chapter.Status.DONE, content="分類公開正文"))
        Book.objects.create(owner=self.author, title="停用分類作品", is_public=True, genre=disabled)
        Book.objects.create(owner=self.author, title="私人分類作品", genre=private_genre)
        expected = "https://stories.example/books/?" + urlencode({"genre": genre.name})
        self.assertEqual(_locations(self._section("genres")), [expected])
        response = self.client.get(reverse("books:shelf"), {"genre": genre.name})
        self.assertEqual(response.status_code, 200)
        index = _locations(seo_crawling.sitemap_index(self._request()))
        self.assertIn("https://stories.example/sitemap-genres.xml", index)

    def test_public_shelf_is_not_in_sitemap_when_only_unpublished_catalog_entries_exist(self):
        Book.objects.exclude(pk=self.empty.pk).update(is_public=False)
        self.assertEqual(_locations(self._section("books")), [])
        self.assertNotIn("https://stories.example/books/", _locations(self._section("static")))
        Book.objects.filter(pk=self.empty.pk).update(is_public=False)
        self.assertNotIn("https://stories.example/books/", _locations(self._section("static")))

    def test_pagination_is_complete_stable_and_indexed_without_duplicates(self):
        with patch.object(seo_crawling, "SITEMAP_PAGE_SIZE", 1):
            first = _locations(self._section("books"))
            second = _locations(self._section("books", "?p=2"))
            self.assertEqual(first + second, [
                f"https://stories.example/books/{self.book.pk}/overview/",
                f"https://stories.example/books/{self.other.pk}/overview/",
            ])
            index = _locations(seo_crawling.sitemap_index(self._request()))
            self.assertIn("https://stories.example/sitemap-books.xml?p=2", index)
            self.assertNotIn("https://stories.example/sitemap-books.xml?p=1", index)

    def test_unknown_sections_and_invalid_pages_are_404_and_post_is_405(self):
        for url in ("/sitemap-secrets.xml", "/sitemap-books.xml?p=bad", "/sitemap-books.xml?p=0", "/sitemap-books.xml?p=999999"):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 404)
        for name in ("seo:robots_txt", "seo:sitemap_index"):
            self.assertEqual(self.client.post(reverse(name)).status_code, 405)
            self.assertEqual(self.client.head(reverse(name)).status_code, 200)

    def test_xml_escapes_absolute_locations_including_query_ampersands(self):
        with patch.object(seo_crawling, "absolute_url", side_effect=lambda request, path: "https://stories.example" + path + "?a=1&b=2"):
            response = self._section("books")
        self.assertIn(b"?a=1&amp;b=2", response.content)
        self.assertTrue(all(url.endswith("?a=1&b=2") for url in _locations(response)))

    def test_book_and_chapter_query_counts_do_not_grow_with_content(self):
        initial_genre = Genre.objects.create(name="查詢分類")
        Book.objects.filter(pk=self.book.pk).update(genre=initial_genre)
        before = {}
        for section in ("books", "chapters", "genres"):
            with CaptureQueriesContext(connection) as queries:
                self._section(section)
            before[section] = len(queries)
        with CaptureQueriesContext(connection) as index_queries:
            seo_crawling.sitemap_index(self._request())
        index_count = len(index_queries)
        new_genres = Genre.objects.bulk_create([Genre(name=f"新增分類 {index}") for index in range(8)])
        new_books = Book.objects.bulk_create([
            Book(owner=self.author, title=f"新增作品 {index}", is_public=True, genre=genre)
            for index, genre in enumerate(new_genres)
        ])
        publish_chapters(Chapter.objects.bulk_create([
            Chapter(book=book, order=order, status=Chapter.Status.DONE, content="新增正文")
            for book in new_books for order in (2, 9, 20)
        ]))
        for section in ("books", "chapters", "genres"):
            with self.subTest(section=section), CaptureQueriesContext(connection) as queries:
                response = self._section(section)
            self.assertEqual(len(queries), before[section])
            self.assertLessEqual(len(queries), 6)
            self.assertTrue(_locations(response))
            self.assertFalse(any('"books_chapter"."content"' in query["sql"].split(" FROM ")[0] for query in queries))
        with CaptureQueriesContext(connection) as index_queries:
            seo_crawling.sitemap_index(self._request())
        self.assertEqual(len(index_queries), index_count)
        self.assertLessEqual(index_count, 10)

    def test_production_limit_is_5000_and_large_section_is_paged(self):
        self.assertEqual(seo_crawling.SITEMAP_PAGE_SIZE, 5000)
        books = Book.objects.bulk_create([
            Book(owner=self.author, title=f"大量作品 {index}", is_public=True) for index in range(5001)
        ])
        publish_chapters(Chapter.objects.bulk_create([
            Chapter(book=book, status=Chapter.Status.DONE, content="公開正文") for book in books
        ]))
        first = _locations(self._section("books"))
        second = _locations(self._section("books", "?p=2"))
        self.assertEqual(len(first), 5000)
        self.assertEqual(len(second), 3)
        self.assertFalse(set(first) & set(second))
        self.assertEqual(len(set(first + second)), 5003)
