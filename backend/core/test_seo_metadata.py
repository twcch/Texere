"""SEO 實際 HTML、權限、canonical、結構化資料及回應標頭的回歸契約。"""
import json
import re
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.exceptions import DisallowedHost, ImproperlyConfigured
from django.db import connection
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from books.models import Book, Chapter, Genre
from books.testing import publish_chapters

from . import views
from .models import SiteConfiguration
from .seo import json_ld, prepare_seo
from .seo_middleware import SearchIndexingMiddleware
from .seo_urls_helpers import (
    absolute_url,
    indexing_enabled,
    public_origin,
    validate_public_base_url,
)

ORIGIN = "https://stories.example"


class _Metadata(HTMLParser):
    def __init__(self, response):
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.metas = {}
        self.canonicals = []
        self.scripts = []
        self.json_scripts = []
        self._in_title = False
        self._json = None
        self.feed(response.content.decode())

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        if tag == "title":
            self._in_title = True
        elif tag == "meta":
            key = attrs.get("name") or attrs.get("property")
            if key:
                self.metas.setdefault(key, []).append(attrs.get("content", ""))
        elif tag == "link" and attrs.get("rel") == "canonical":
            self.canonicals.append(attrs.get("href", ""))
        elif tag == "script":
            self.scripts.append(attrs)
            if attrs.get("type") == "application/ld+json":
                self._json = {"attrs": attrs, "text": ""}

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        if self._json is not None:
            self._json["text"] += data

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        if tag == "script" and self._json is not None:
            self.json_scripts.append(self._json)
            self._json = None

    def meta(self, name):
        values = self.metas.get(name, [])
        return values[0] if values else ""

    def graph(self):
        return json.loads(self.json_scripts[0]["text"])["@graph"]

    def nodes(self, kind):
        return [node for node in self.graph() if node["@type"] == kind]


@override_settings(ALLOWED_HOSTS=["testserver", "stories.example", "localhost", "127.0.0.1", "[::1]"])
class SeoUrlHelperTests(SimpleTestCase):
    def setUp(self):
        self.factory = RequestFactory()

    def test_fixed_origin_trims_only_trailing_slashes_and_accepts_port(self):
        for value, expected in (
            (" https://stories.example:8443/// ", "https://stories.example:8443"),
            ("http://stories.example/", "http://stories.example"),
            (ORIGIN, ORIGIN),
        ):
            with self.subTest(value=value):
                self.assertEqual(validate_public_base_url(value), expected)
        self.assertEqual(validate_public_base_url(""), "")
        with override_settings(TEXERE_PUBLIC_BASE_URL=ORIGIN):
            self.assertEqual(absolute_url(self.factory.get("/", HTTP_HOST="testserver"), "/books/"), ORIGIN + "/books/")

    def test_invalid_configured_origin_rejects_path_credentials_query_and_bad_scheme(self):
        for value in ("stories.example", "ftp://stories.example", "https://user:pw@stories.example",
                      "https://stories.example/path", "https://stories.example?q=x", "https://stories.example#x",
                      "https://stories.example:bad", "https://stories.example:99999", "https://story example"):
            with self.subTest(value=value), self.assertRaises(ImproperlyConfigured):
                validate_public_base_url(value)

    def test_configured_origin_rejects_empty_query_and_fragment_delimiters(self):
        request = self.factory.get("/")
        for suffix in ("?", "#", "?#"):
            with self.subTest(suffix=suffix), override_settings(TEXERE_PUBLIC_BASE_URL=ORIGIN + suffix):
                with self.assertRaises(ImproperlyConfigured):
                    absolute_url(request, "/books/")

    def test_absolute_urls_reject_external_or_ambiguous_paths(self):
        request = self.factory.get("/")
        for path in ("https://other.example/", "//other.example/", "relative", "/\\other.example/"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                absolute_url(request, path)

    @override_settings(TEXERE_PUBLIC_BASE_URL=ORIGIN)
    def test_configured_origin_still_validates_request_host(self):
        with self.assertRaises(DisallowedHost):
            public_origin(self.factory.get("/", HTTP_HOST="attacker.example"))

    @override_settings(TEXERE_PUBLIC_BASE_URL="", TEXERE_SEO_INDEXING_ENABLED=True)
    def test_development_and_private_addresses_do_not_enable_indexing(self):
        for host in ("localhost", "localhost:8000", "127.0.0.1", "[::1]", "192.168.1.3"):
            with self.subTest(host=host), override_settings(ALLOWED_HOSTS=[host.split(":")[0] if not host.startswith("[") else "[::1]"]):
                self.assertFalse(indexing_enabled(self.factory.get("/", HTTP_HOST=host)))
        self.assertTrue(indexing_enabled(self.factory.get("/", HTTP_HOST="stories.example")))

    @override_settings(TEXERE_PUBLIC_BASE_URL=ORIGIN, TEXERE_SEO_INDEXING_ENABLED=False)
    def test_staging_disable_wins_over_public_origin_and_json_escape_round_trips(self):
        self.assertFalse(indexing_enabled(self.factory.get("/")))
        payload = {"text": '</script><script>alert("x")</script>&閱讀'}
        encoded = json_ld(payload)
        self.assertNotIn("<", encoded)
        self.assertNotIn("&", encoded)
        self.assertEqual(json.loads(encoded), payload)


@override_settings(
    TEXERE_PUBLIC_BASE_URL=ORIGIN, TEXERE_SEO_INDEXING_ENABLED=True,
    ACTIVITY_LOG_READS=False, ACTIVITY_LOG_ANONYMOUS=False, ECPAY_ENABLED=False,
)
class SeoMetadataTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model()
        cls.author = users.objects.create_user(
            "private-author-login", pen_name="公開作者署名", email="never-public@example.test",
            birth_date="1987-03-14",
        )
        cls.reader = users.objects.create_user("seo-reader", pen_name="讀者署名", birth_date="1990-02-01")
        cls.staff = users.objects.create_superuser("seo-metadata-admin", birth_date="1990-02-01")
        cls.genre = Genre.objects.create(name="SEO 奇幻分類")
        cls.age_genre = Genre.objects.create(name="SEO 限制分類", is_age_restricted=True)
        cls.book = Book.objects.create(
            owner=cls.author, title="公開故事書名", blurb="故事的公開簡介。", genre=cls.genre, is_public=True,
        )
        cls.first = publish_chapters(Chapter.objects.create(
            book=cls.book, order=2, title="第一次相遇", status=Chapter.Status.DONE,
            content="公開閱讀的第一章。\n逐步展開故事，這是可索引的正文。",
        ))
        # 付費章節退役後，中間的章節也是完整公開、可索引的一般章節。
        cls.second = publish_chapters(Chapter.objects.create(
            book=cls.book, order=8, title="第二次相遇", status=Chapter.Status.DONE,
            content="第二章的公開正文。" * 30 + "SECOND-CHAPTER-BODY",
        ))
        cls.third = publish_chapters(Chapter.objects.create(
            book=cls.book, order=15, title="公開第三章", status=Chapter.Status.DONE, content="第三章公開全文。",
        ))
        cls.private_book = Book.objects.create(owner=cls.author, title="PRIVATE-TITLE-SECRET")
        publish_chapters(Chapter.objects.create(book=cls.private_book, status=Chapter.Status.DONE, content="PRIVATE-BODY-SECRET"))
        cls.age_book = Book.objects.create(
            owner=cls.author, title="AGE-TITLE-SECRET", is_public=True, genre=cls.age_genre,
        )
        publish_chapters(Chapter.objects.create(book=cls.age_book, status=Chapter.Status.DONE, content="AGE-BODY-SECRET"))
        cls.empty_book = Book.objects.create(owner=cls.author, title="只有草稿的作品", is_public=True)
        Chapter.objects.create(book=cls.empty_book, content="DRAFT-BODY-SECRET")
        # 前一個測試類別可能留下已回滾的設定快取；清掉才會重新建立這裡的那一筆。
        cache.clear()
        config = SiteConfiguration.get()
        config.chat_enabled = False
        config.save(update_fields=["chat_enabled"])

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def rendered(self, url, *, status=200):
        response = self.client.get(url)
        self.assertEqual(response.status_code, status)
        return response, _Metadata(response)

    def assert_public(self, response, metadata, canonical, *, schema=True):
        self.assertTrue(metadata.title.strip())
        self.assertEqual(metadata.canonicals, [ORIGIN + canonical])
        self.assertTrue(metadata.meta("description"))
        self.assertEqual(metadata.meta("robots"), "index, follow, max-image-preview:large")
        self.assertEqual(response["X-Robots-Tag"], metadata.meta("robots"))
        self.assertEqual(metadata.meta("og:url"), ORIGIN + canonical)
        for key in ("og:title", "og:description", "og:image", "og:image:alt", "twitter:title",
                    "twitter:description", "twitter:image", "twitter:image:alt"):
            self.assertTrue(metadata.meta(key), key)
        self.assertEqual(metadata.meta("twitter:card"), "summary_large_image")
        self.assertEqual(metadata.meta("og:image"), ORIGIN + "/static/images/social-cover.png")
        if schema:
            self.assertEqual(len(metadata.json_scripts), 1)
            self.assertEqual(json.loads(metadata.json_scripts[0]["text"])["@context"], "https://schema.org")

    def assert_noindex(self, response, metadata=None):
        self.assertIn("noindex", response["X-Robots-Tag"])
        if metadata is not None:
            self.assertIn("noindex", metadata.meta("robots"))

    def add_books(self, count=13):
        books = Book.objects.bulk_create([
            Book(owner=self.author, title=f"公開追加小說 {index}", is_public=True, genre=self.genre)
            for index in range(count)
        ])
        publish_chapters(Chapter.objects.bulk_create([Chapter(book=book, status=Chapter.Status.DONE, content="公開追加正文。") for book in books]))

    def test_home_has_complete_metadata_and_brand_website_schema(self):
        response, metadata = self.rendered(reverse("books:home"))
        self.assert_public(response, metadata, "/")
        self.assertEqual(len(metadata.nodes("WebSite")), 1)
        self.assertEqual(metadata.nodes("WebSite")[0]["url"], ORIGIN + "/")
        self.assertNotIn("PRIVATE-TITLE-SECRET", metadata.json_scripts[0]["text"])

    def test_shelf_item_list_points_to_book_overviews(self):
        response, metadata = self.rendered(reverse("books:shelf"))
        self.assert_public(response, metadata, "/books/")
        urls = [item["url"] for item in metadata.nodes("ItemList")[0]["itemListElement"]]
        self.assertIn(ORIGIN + reverse("books:book_detail", args=[self.book.pk]), urls)
        self.assertNotIn("AGE-TITLE-SECRET", metadata.json_scripts[0]["text"])

    def test_shelf_page_two_self_canonicalizes_and_has_distinct_title(self):
        self.add_books()
        first, first_meta = self.rendered("/books/")
        second, second_meta = self.rendered("/books/?page=2")
        self.assert_public(second, second_meta, "/books/?page=2")
        self.assertNotEqual(first_meta.title, second_meta.title)
        self.assertNotIn("noindex", first["X-Robots-Tag"])

    def test_single_public_category_is_indexable_and_preserves_unicode_filter(self):
        response, metadata = self.rendered("/books/?genre=SEO%20%E5%A5%87%E5%B9%BB%E5%88%86%E9%A1%9E")
        self.assertEqual(parse_qs(urlsplit(metadata.canonicals[0]).query), {"genre": [self.genre.name]})
        self.assertNotIn("noindex", response["X-Robots-Tag"])
        self.assertIn(self.genre.name, metadata.title)

    def test_search_sort_state_and_combined_filters_are_noindex(self):
        for query in ("q=公開", "sort=length", "state=serial", "genre=SEO+奇幻分類&state=serial"):
            with self.subTest(query=query):
                response, metadata = self.rendered("/books/?" + query)
                self.assert_noindex(response, metadata)
                self.assertTrue(metadata.canonicals)
                self.assertFalse(metadata.json_scripts)

    def test_empty_search_and_unknown_genre_are_noindex(self):
        for query in ("q=不存在的書", "genre=不存在的分類"):
            with self.subTest(query=query):
                response, metadata = self.rendered("/books/?" + query)
                self.assert_noindex(response, metadata)

    def test_pagination_uses_effective_page_for_invalid_or_out_of_range_input(self):
        self.add_books()
        for value, expected in (("999999", 2), ("bad", 1), ("0", 2), ("1", 1)):
            with self.subTest(value=value):
                response, metadata = self.rendered("/books/?page=" + value)
                actual = response.context["page_obj"].number
                self.assertEqual(actual, expected)
                suffix = f"?page={actual}" if actual > 1 else ""
                self.assertEqual(metadata.canonicals, [ORIGIN + "/books/" + suffix])

    def test_tracking_and_reader_ui_parameters_do_not_enter_canonical(self):
        # 已退役的價格篩選（舊連結的 ?price=）現在也只是會被忽略的雜訊參數。
        suffix = "?utm_source=private&return_to=%2Fmy%2Freading%2F&from=mine&noise=secret&price=paid"
        for url in ("/", "/books/", reverse("books:reader", args=[self.book.pk])):
            with self.subTest(url=url):
                _, metadata = self.rendered(url + suffix)
                self.assertTrue(metadata.canonicals)
                self.assertFalse(urlsplit(metadata.canonicals[0]).query)
                self.assertNotIn("private", metadata.meta("og:url"))

    def test_overview_book_schema_never_contains_chapter_text_or_private_member_data(self):
        url = reverse("books:book_detail", args=[self.book.pk])
        response, metadata = self.rendered(url)
        self.assert_public(response, metadata, url)
        book = metadata.nodes("Book")[0]
        self.assertEqual(book["name"], self.book.title)
        self.assertEqual(book["author"]["name"], self.author.pen_name)
        self.assertEqual(book["author"]["url"], ORIGIN + reverse("books:author_detail", args=[self.author.pk]))
        text = response.content.decode()
        for secret in ("SECOND-CHAPTER-BODY", self.first.content, self.author.email, "1987-03-14", self.author.username):
            self.assertNotIn(secret, text)

    def test_first_chapter_alias_and_explicit_chapter_share_one_canonical(self):
        canonical = reverse("books:reader_chapter", args=[self.book.pk, 1])
        for url in (reverse("books:reader", args=[self.book.pk]), canonical):
            with self.subTest(url=url):
                response, metadata = self.rendered(url)
                self.assert_public(response, metadata, canonical)
                self.assertEqual(metadata.nodes("Chapter")[0]["name"], self.first.title)

    def test_chapter_after_sparse_raw_orders_keeps_published_sequence_number(self):
        url = reverse("books:reader_chapter", args=[self.book.pk, 3])
        response, metadata = self.rendered(url)
        self.assert_public(response, metadata, url)
        self.assertEqual(response.context["chapter"].pk, self.third.pk)
        self.assertIn(self.third.content, metadata.meta("description"))

    def test_middle_chapter_metadata_is_indexable_and_uses_only_published_text_for_every_viewer(self):
        # 作者發布後又改了草稿：任何身分看到的 metadata 都只能來自發布版本，作者本人也不例外。
        Chapter.objects.filter(pk=self.second.pk).update(title="UNPUBLISHED-EDIT-TITLE", content="UNPUBLISHED-EDIT-BODY")
        url = reverse("books:reader_chapter", args=[self.book.pk, 2])
        for user in (None, self.author, self.reader):
            with self.subTest(user=user):
                self.client.logout()
                if user:
                    self.client.force_login(user)
                response, metadata = self.rendered(url)
                self.assert_public(response, metadata, url)
                self.assertEqual(response.context["chapter"].pk, self.second.pk)
                self.assertEqual(metadata.nodes("Chapter")[0]["name"], self.second.title)
                self.assertIn(self.second.title, metadata.title)
                self.assertIn("第二章的公開正文。", metadata.meta("description"))
                exposed = metadata.title + json.dumps(metadata.metas, ensure_ascii=False) + metadata.json_scripts[0]["text"]
                for draft in ("UNPUBLISHED-EDIT-TITLE", "UNPUBLISHED-EDIT-BODY"):
                    self.assertNotIn(draft, exposed)
                if user is None:
                    self.assertNotContains(response, "UNPUBLISHED-EDIT-BODY")

    def test_overview_unpublished_private_and_age_books_are_404_for_all_roles(self):
        for user in (None, self.author, self.staff):
            self.client.logout()
            if user:
                self.client.force_login(user)
            for book in (self.private_book, self.age_book, self.empty_book):
                with self.subTest(user=user, book=book):
                    response = self.client.get(reverse("books:book_detail", args=[book.pk]))
                    self.assertEqual(response.status_code, 404)
                    self.assert_noindex(response)

    def test_private_and_age_reader_preserve_authorization_and_noindex(self):
        private_url = reverse("books:reader", args=[self.private_book.pk])
        self.assertEqual(self.client.get(private_url).status_code, 404)
        response = self.client.get(reverse("books:reader", args=[self.age_book.pk]))
        self.assertEqual(response.status_code, 403)
        self.assert_noindex(response)
        self.client.force_login(self.author)
        for book in (self.private_book, self.age_book):
            response, metadata = self.rendered(reverse("books:reader", args=[book.pk]))
            self.assert_noindex(response, metadata)
            self.assertFalse(metadata.json_scripts)

    def test_blank_finished_chapter_and_draft_only_reader_are_noindex(self):
        Chapter.objects.filter(pk=self.first.pk).update(content=" \n\t ")
        publish_chapters(Chapter.objects.filter(pk=self.first.pk))
        for book in (self.book, self.empty_book):
            with self.subTest(book=book):
                response, metadata = self.rendered(reverse("books:reader", args=[book.pk]))
                self.assert_noindex(response, metadata)
                self.assertFalse(metadata.json_scripts)

    def test_invalid_chapter_number_is_true_404(self):
        # 只有 3 個已發布章節：第 4 章與極大的章次都是壞網址，不能默默顯示其他章。
        for order in (4, 99999):
            with self.subTest(order=order):
                invalid = self.client.get(reverse("books:reader_chapter", args=[self.book.pk, order]))
                self.assertEqual(invalid.status_code, 404)
                self.assert_noindex(invalid)

    def test_overview_query_count_does_not_grow_with_longer_directory(self):
        url = reverse("books:book_detail", args=[self.book.pk])
        self.client.get(url)
        with CaptureQueriesContext(connection) as before:
            self.client.get(url)
        publish_chapters(Chapter.objects.bulk_create([
            Chapter(book=self.book, order=20 + index, title=f"追加章 {index}", status=Chapter.Status.DONE, content="不得額外讀取正文")
            for index in range(18)
        ]))
        with CaptureQueriesContext(connection) as after:
            response = self.client.get(url)
        self.assertEqual(len(before), len(after))
        self.assertNotContains(response, "不得額外讀取正文")
        self.assertFalse(any('"books_chapter"."content"' in query["sql"].split(" FROM ")[0] for query in after))

    def test_shelf_metadata_query_count_does_not_grow_with_more_books(self):
        self.client.get("/books/")
        with CaptureQueriesContext(connection) as before:
            self.client.get("/books/")
        self.add_books(20)
        with CaptureQueriesContext(connection) as after:
            self.client.get("/books/")
        self.assertEqual(len(before), len(after))

    def test_support_packs_login_forms_and_member_pages_are_noindex(self):
        restricted = self.client.get(reverse("books:support_packs"))
        self.assertEqual(restricted.status_code, 302)
        self.assertIn(reverse("accounts:login"), restricted["Location"])
        self.assert_noindex(restricted)
        for name in ("accounts:login", "accounts:register"):
            response, metadata = self.rendered(reverse(name))
            self.assert_noindex(response, metadata)
        self.client.force_login(self.reader)
        for name in ("books:support_packs", "accounts:account", "books:my_books", "books:reading_library"):
            response, metadata = self.rendered(reverse(name))
            self.assert_noindex(response, metadata)

    def test_admin_api_and_download_responses_have_noindex_headers(self):
        self.client.force_login(self.staff)
        response = self.client.get(reverse("admin:index"))
        self.assertEqual(response.status_code, 200)
        self.assert_noindex(response)
        self.client.force_login(self.author)
        for url in (reverse("api:book_content", args=[self.book.pk]), reverse("books:export_book", args=[self.book.pk])):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200)
            self.assert_noindex(response)
        self.assertIn("attachment", response["Content-Disposition"])

    def test_error_handlers_keep_real_http_statuses_and_are_noindex(self):
        request = RequestFactory().get("/does-not-exist/")
        handlers = ((400, views.bad_request), (403, views.permission_denied), (404, views.page_not_found))
        for status, handler in handlers:
            with self.subTest(status=status):
                response = SearchIndexingMiddleware(lambda req: handler(req, Exception()))(request)
                self.assertEqual(response.status_code, status)
                self.assert_noindex(response)
        response = SearchIndexingMiddleware(views.server_error)(request)
        self.assertEqual(response.status_code, 500)
        self.assert_noindex(response)

    def test_maintenance_is_503_with_retry_after_and_noindex(self):
        config = SiteConfiguration.get()
        config.maintenance_mode = True
        config.save(update_fields=["maintenance_mode"])
        response, metadata = self.rendered("/", status=503)
        self.assert_noindex(response, metadata)
        self.assertEqual(response["Retry-After"], "3600")
        self.assertFalse(metadata.json_scripts)
        api = self.client.get(reverse("api:book", args=[self.book.pk]))
        self.assertEqual(api.status_code, 503)
        self.assert_noindex(api)

    def test_json_ld_cannot_create_script_from_malicious_public_text(self):
        malicious = '</script><script id="seo-injected">alert("x")</script>&閱讀'
        Book.objects.filter(pk=self.book.pk).update(title=malicious)
        response, metadata = self.rendered(reverse("books:book_detail", args=[self.book.pk]))
        self.assertEqual(metadata.nodes("Book")[0]["name"], malicious)
        self.assertNotIn('<script id="seo-injected">', response.content.decode())
        self.assertFalse(any(script.get("id") == "seo-injected" for script in metadata.scripts))
        self.assertIn("\\u003c/script\\u003e", metadata.json_scripts[0]["text"])

    def test_structured_data_nonce_matches_csp_on_each_request(self):
        nonces = []
        for _ in range(2):
            response, metadata = self.rendered("/")
            nonce = re.search(r"'nonce-([^']+)'", response["Content-Security-Policy"]).group(1)
            nonces.append(nonce)
            self.assertEqual(metadata.json_scripts[0]["attrs"]["nonce"], nonce)
        self.assertNotEqual(*nonces)

    def test_fixed_origin_and_indexing_disable_are_consistent_in_actual_html(self):
        response, metadata = self.rendered("/")
        self.assertEqual(metadata.canonicals, [ORIGIN + "/"])
        self.assertEqual(metadata.nodes("WebSite")[0]["url"], ORIGIN + "/")
        with override_settings(TEXERE_SEO_INDEXING_ENABLED=False):
            response, metadata = self.rendered("/")
            self.assert_noindex(response, metadata)
            self.assertEqual(metadata.canonicals, [ORIGIN + "/"])
        with override_settings(TEXERE_PUBLIC_BASE_URL=""):
            response = self.client.get("/", HTTP_HOST="localhost")
            self.assertEqual(response.status_code, 200)
            metadata = _Metadata(response)
            self.assert_noindex(response, metadata)
            self.assertEqual(metadata.canonicals, ["http://localhost/"])

    def test_preview_and_non_get_contexts_do_not_become_indexable(self):
        response, metadata = self.rendered("/?ad_preview=1")
        self.assert_noindex(response, metadata)
        request = RequestFactory().post("/")
        request.resolver_match = type("Match", (), {"view_name": "books:home"})()
        request.csp_nonce = "test-nonce"
        result = prepare_seo({"request": request, "site_config": {"site_name": "測試網站"}})
        self.assertFalse(result["indexable"])
        self.assertFalse(result["canonical"])
