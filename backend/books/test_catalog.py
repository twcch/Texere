"""標籤的作者權限、輸入保存、探索篩選與固定查詢量回歸。"""
import re
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.core.cache import cache
from django.db import connection
from django.test import Client, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from books.testing import publish_chapters
from core.testing import lock_conflict
from core.texts import site_text

from .catalog import normalize_tag_filter, prefetch_public_tags
from .catalog_models import BookTag, BookTagLink
from .discovery import discovery_context
from .duplication import duplicate_book
from .models import Book, Chapter, Genre


class CatalogTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.author = User.objects.create_user(username="catalog-author", birth_date="1990-01-01")
        cls.reader = User.objects.create_user(username="catalog-reader", birth_date="1990-01-01")
        cls.other = User.objects.create_user(username="catalog-other", birth_date="1990-01-01")
        cls.inactive = User.objects.create_user(username="catalog-inactive", birth_date="1990-01-01", is_active=False)
        cls.genre = Genre.objects.create(name="標籤測試分類")
        cls.book = cls.make_book("公開標籤作品", genre=cls.genre)
        cls.second = cls.make_book("第二部作品", genre=cls.genre)
        cls.zero = cls.make_book("零資料作品")
        cls.private = cls.make_book("PRIVATE_TAG_SECRET", public=False)
        cls.draft = cls.make_book("未完成作品", done=False)
        restricted_genre = Genre.objects.create(name="標籤限齡", is_age_restricted=True)
        cls.restricted = cls.make_book("RESTRICTED_TAG_SECRET", genre=restricted_genre)
        cls.fantasy = BookTag.objects.create(name="奇幻")
        cls.love = BookTag.objects.create(name="戀愛")
        for book in (cls.book, cls.private, cls.draft, cls.restricted):
            BookTagLink.objects.create(book=book, tag=cls.fantasy)
        BookTagLink.objects.create(book=cls.second, tag=cls.love)

    @classmethod
    def make_book(cls, title, *, public=True, done=True, genre=None):
        book = Book.objects.create(owner=cls.author, title=title, is_public=public, genre=genre)
        publish_chapters(Chapter.objects.create(book=book, status=Chapter.Status.DONE if done else Chapter.Status.DRAFT,
                               content="CATALOG_BODY_SECRET", word_count=100))
        return book

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.tag_url = reverse("books:book_tags", args=[self.book.pk])

    def test_only_author_with_age_access_can_edit_and_csrf_is_required(self):
        self.assertEqual(self.client.get(self.tag_url).status_code, 302)
        self.client.force_login(self.reader)
        self.assertEqual(self.client.get(self.tag_url).status_code, 404)
        self.reader.is_staff = True
        self.reader.save(update_fields=["is_staff"])
        self.assertEqual(self.client.post(self.tag_url, {"tags": "其他"}).status_code, 404)
        self.client.force_login(self.author)
        self.assertEqual(self.client.get(self.tag_url).status_code, 200)
        secure = Client(enforce_csrf_checks=True)
        secure.force_login(self.author)
        self.assertEqual(secure.post(self.tag_url, {"tags": "其他"}).status_code, 403)
        self.author.birth_date = timezone.localdate().replace(year=timezone.localdate().year - 19)
        self.author.save(update_fields=["birth_date"])
        restricted_url = reverse("books:book_tags", args=[self.restricted.pk])
        self.assertEqual(self.client.get(restricted_url).status_code, 403)
        self.assertEqual(self.client.post(restricted_url, {"tags": "其他"}).status_code, 403)

    def test_studio_lists_tags_and_cover_under_the_models_in_global_settings(self):
        self.client.force_login(self.author)
        html = self.client.get(reverse("books:studio", args=[self.book.pk]), follow=True).content.decode()
        tags = f'href="{self.tag_url}"'
        cover = f'href="{reverse("books:book_cover", args=[self.book.pk])}"'
        start = html.index('class="workspace-topbar"')
        topbar = html[start:html.index("</header>", start)]
        self.assertNotIn(tags, topbar)
        self.assertNotIn(cover, topbar)
        start = html.index('class="workspace-settings-side"')
        side = html[start:html.index("</main>", start)]
        self.assertIn('data-tab-panel="settings"', side[:side.index(">")])
        self.assertLess(side.index('class="workspace-models"'), side.index(tags))
        self.assertLess(side.index(tags), side.index(cover))
        self.assertIn(site_text("studio.book_extras_title"), side)

    def test_my_books_cards_leave_tags_and_cover_to_the_studio(self):
        # 我的書櫃的作品卡不放作品標籤與作品封面，只能從工作台的全局設定欄進入。
        self.client.force_login(self.author)
        html = self.client.get(reverse("books:my_books")).content.decode()
        self.assertIn(f'href="{reverse("books:studio", args=[self.book.pk])}"', html)
        self.assertNotIn(f'href="{self.tag_url}"', html)
        self.assertNotIn(f'href="{reverse("books:book_cover", args=[self.book.pk])}"', html)

    def test_tags_and_cover_pages_keep_the_studio_header_with_global_settings_current(self):
        self.client.force_login(self.author)
        studio = reverse("books:studio", args=[self.book.pk])
        for url in (self.tag_url, reverse("books:book_cover", args=[self.book.pk])):
            with self.subTest(url=url):
                html = self.client.get(url).content.decode()
                start = html.index('class="workspace-topbar"')
                topbar = html[start:html.index("</header>", start)]
                self.assertIn(self.book.title, topbar)
                self.assertIn(f'href="{reverse("books:setting_history", args=[self.book.pk])}"', topbar)
                # 匯出稿件只在工作台的「瀏覽全文」分頁。
                self.assertNotIn("data-book-export", html)
                # 這些頁面以按鈕送出，不沿用工作台的自動儲存狀態；返回書櫃只由頂列提供。
                self.assertNotIn("workspace-savebar", html)
                self.assertNotIn("cover-back", html)
                navigation = html.split('class="subnav-inner"', 1)[1].split("</nav>", 1)[0]
                current = re.findall(r'<a href="([^"]+)"[^>]*aria-current="([^"]+)"', navigation)
                self.assertEqual(current, [(f"{studio}?tab=settings", "true")])
                self.assertNotIn("data-tab-link", navigation)
                self.assertNotIn("/js/book-export.js", html)
                # 站台導覽和工作台一樣亮起「我的書櫃」。
                self.assertIn(f'<a href="{reverse("books:my_books")}" aria-current="page">', html)

    def test_history_and_recap_pages_keep_the_studio_header_and_mark_their_topbar_button(self):
        self.client.force_login(self.author)
        for name in ("books:setting_history", "books:book_recaps"):
            url = reverse(name, args=[self.book.pk])
            with self.subTest(name=name):
                html = self.client.get(url).content.decode()
                start = html.index('class="workspace-topbar"')
                topbar = html[start:html.index("</header>", start)]
                self.assertIn(self.book.title, topbar)
                # 匯出稿件只在工作台的「瀏覽全文」分頁。
                self.assertNotIn("data-book-export", html)
                # 這兩頁由頂列按鈕進入，不是頁籤：頂列對應的按鈕標示目前頁面，頁籤都不亮。
                self.assertEqual(re.findall(r'<a [^>]*href="([^"]+)"[^>]*aria-current="page"', topbar), [url])
                navigation = html.split('class="subnav-inner"', 1)[1].split("</nav>", 1)[0]
                self.assertNotIn("aria-current", navigation)
                self.assertNotIn("is-current", navigation)
                self.assertNotIn("workspace-savebar", html)
                self.assertNotIn("/js/book-export.js", html)
                self.assertIn(f'<a href="{reverse("books:my_books")}" aria-current="page">', html)

    def test_normalized_duplicate_tags_share_rows_and_empty_submission_removes_links(self):
        self.client.force_login(self.author)
        response = self.client.post(self.tag_url, {"tags": "ＡＢＣ， abc , 奇幻，奇幻"})
        self.assertRedirects(response, self.tag_url)
        self.assertEqual(set(self.book.tag_links.values_list("tag__name", flat=True)), {"abc", "奇幻"})
        self.assertEqual(BookTag.objects.filter(name="abc").count(), 1)
        self.assertRedirects(self.client.post(self.tag_url, {"tags": ""}), self.tag_url)
        self.assertFalse(self.book.tag_links.exists())
        self.assertTrue(BookTag.objects.filter(pk=self.fantasy.pk).exists())

    def test_bulk_tag_changes_keep_existing_links_and_resubmission_does_not_write(self):
        self.client.force_login(self.author)
        existing = self.book.tag_links.get()
        names = ["奇幻", "戀愛", *(f"新標籤{n}" for n in range(8))]

        def save():
            with CaptureQueriesContext(connection) as queries:
                result = self.client.post(self.tag_url, {"tags": "，".join(names)})
            self.assertEqual(result.status_code, 302)
            return [q["sql"].split()[0] for q in queries if '"books_booktag' in q["sql"]
                    and q["sql"].startswith(("INSERT", "UPDATE", "DELETE"))]

        self.assertEqual(save(), ["INSERT", "INSERT"])
        self.assertEqual(save(), [])
        self.assertCountEqual(self.book.tag_links.values_list("tag__name", flat=True), names)
        self.assertEqual(self.book.tag_links.get(tag=self.fantasy).pk, existing.pk)

    def test_overlong_and_too_many_tags_preserve_full_bound_input_and_existing_links(self):
        self.client.force_login(self.author)
        for raw in ("長" * 21, "，".join(f"標籤{n}" for n in range(11)), "奇幻\n<script>原稿</script>"):
            response = self.client.post(self.tag_url, {"tags": raw})
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.context["form"].errors)
            self.assertEqual(response.context["form"]["tags"].value(), raw)
            self.assertEqual(list(self.book.tag_links.values_list("tag__name", flat=True)), ["奇幻"])
            self.assertNotContains(response, "<script>原稿</script>")

    def test_invalid_tag_errors_name_the_offending_tag_and_link_to_the_field(self):
        self.client.force_login(self.author)
        response = self.client.post(self.tag_url, {"tags": "奇幻，" + "長" * 21 + "，冒險"})
        self.assertContains(response, "標籤「" + "長" * 21 + "」不符合規則")
        self.assertContains(response, 'aria-describedby="catalog-tags-help catalog-tags-error"')
        very_long = "超" * 30
        response = self.client.post(self.tag_url, {"tags": very_long})
        self.assertContains(response, "標籤「" + "超" * 24 + "…」不符合規則")
        response = self.client.post(self.tag_url, {"tags": "奇\x07幻"})
        self.assertContains(response, "標籤「奇\ufffd幻」不符合規則")
        self.assertEqual(list(self.book.tag_links.values_list("tag__name", flat=True)), ["奇幻"])

    def test_database_lock_preserves_bound_tags_and_previous_relations(self):
        self.client.force_login(self.author)
        raw = "奇幻，等待儲存"
        with patch("books.catalog.BookTagLink.objects.bulk_create", side_effect=lock_conflict()):
            response = self.client.post(self.tag_url, {"tags": raw})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.context["form"]["tags"].value(), raw)
        self.assertEqual(list(self.book.tag_links.values_list("tag__name", flat=True)), ["奇幻"])
        self.assertFalse(BookTag.objects.filter(name="等待儲存").exists())

    def test_private_duplicate_copies_only_tag_relations(self):
        copied = duplicate_book(self.book)
        self.assertFalse(copied.is_public)
        self.assertEqual(list(copied.tag_links.values_list("tag_id", flat=True)), [self.fantasy.pk])
        self.assertEqual(BookTag.objects.filter(name="奇幻").count(), 1)
        self.assertFalse(copied.reader_bookmarks.exists())

    def test_public_tag_filters_require_done_chapters_and_never_leak_age_or_private_titles(self):
        shelf = reverse("books:shelf")
        response = self.client.get(shelf, {"tag": "奇幻"})
        self.assertEqual([book.pk for book in response.context["books"]], [self.book.pk])
        for book in (self.private, self.restricted, self.draft):
            self.assertNotContains(response, book.title)
        excluded = self.client.get(shelf, {"exclude_tag": "奇幻"})
        self.assertEqual(set(book.pk for book in excluded.context["books"]), {self.second.pk, self.zero.pk})
        self.assertEqual(normalize_tag_filter(" ＡＢＣ "), "abc")
        default = self.client.get(shelf)
        cards = {book.pk: book for book in default.context["books"]}
        self.assertNotIn(self.draft.pk, cards)
        self.assertEqual([link.tag.name for link in cards[self.book.pk].public_tag_links], ["奇幻"])

    def test_tag_filter_chips_keep_other_filters_and_nav_search_fields(self):
        params = {"q": "作品", "genre": self.genre.name, "state": "serial",
                  "sort": "length", "tag": "奇幻", "exclude_tag": "戀愛"}
        response = self.client.get(reverse("books:shelf"), params)
        self.assertEqual(len(response.context["active_filters"]), 5)
        for chip, removed in zip(response.context["active_filters"], ("q", "genre", "state", "tag", "exclude_tag"), strict=True):
            query = parse_qs(urlsplit("?" + chip["query"]).query)
            self.assertEqual(query, {key: [value] for key, value in params.items() if key != removed})
        self.assertContains(response, 'name="tag" value="奇幻"')
        self.assertContains(response, 'name="exclude_tag" value="戀愛"')
        self.assertContains(response, "return_to=")

    def test_tag_and_default_discovery_exclude_inactive_authors(self):
        inactive_book = Book.objects.create(owner=self.inactive, title="停用作者作品", is_public=True)
        publish_chapters(Chapter.objects.create(book=inactive_book, status=Chapter.Status.DONE))
        BookTagLink.objects.create(book=inactive_book, tag=self.fantasy)
        shelf_url = reverse("books:shelf")
        default = self.client.get(shelf_url)
        self.assertNotIn(inactive_book.pk, [book.pk for book in default.context["books"]])
        for params in ({"tag": "奇幻"}, {"exclude_tag": "戀愛"}, {"sort": "length"}):
            response = self.client.get(shelf_url, params)
            self.assertNotIn(inactive_book.pk, [book.pk for book in response.context["books"]])

    def test_public_tag_queries_stay_constant_for_different_catalog_sizes(self):
        shelf_url = reverse("books:shelf")
        filters = ({"tag": "奇幻"}, {"tag": "奇幻", "sort": "length"}, {"exclude_tag": "戀愛"})
        for params in filters:
            self.client.get(shelf_url, params)

        def measure(params):
            with CaptureQueriesContext(connection) as queries:
                response = self.client.get(shelf_url, params)
                self.assertEqual(response.status_code, 200)
            self.assertTrue(all('"books_chapter"."content"' not in query["sql"] for query in queries))
            return len(queries)

        before = [measure(params) for params in filters]
        for number in range(30):
            book = self.make_book(f"更多公開標籤作品{number}")
            BookTagLink.objects.create(book=book, tag=self.fantasy)
        after = [measure(params) for params in filters]
        self.assertEqual(before, after)

    def test_tag_prefetch_never_causes_per_book_queries_in_discovery_context(self):
        from django.test import RequestFactory

        request = RequestFactory().get("/books/", {"tag": "奇幻"})
        request.user = self.reader
        site_text("catalog.exclude_label")
        with self.assertNumQueries(3), CaptureQueriesContext(connection) as queries:
            context = discovery_context(request)
        tag_queries = [query["sql"] for query in queries if query["sql"].startswith('SELECT "books_booktaglink".')]
        self.assertEqual(len(tag_queries), 1)
        self.assertNotIn('FROM "books_chapter"', tag_queries[0])
        with self.assertNumQueries(0):
            rows = list(context["books"])
        with self.assertNumQueries(0):
            self.assertEqual([[link.tag.name for link in book.public_tag_links] for book in rows], [["奇幻"], ["奇幻"]])

    def test_tag_prefetch_rechecks_visibility_for_the_supplied_page(self):
        cards = list(Book.objects.with_published_stats().filter(
            pk__in=[self.book.pk, self.second.pk, self.restricted.pk, self.private.pk],
        ))
        Book.objects.filter(pk=self.second.pk).update(owner=self.inactive)
        with self.assertNumQueries(1):
            prefetch_public_tags(cards, AnonymousUser())
        self.assertEqual([b.pk for b in cards if b.public_tag_links], [self.book.pk])
