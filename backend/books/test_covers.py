"""隨機封面持久化、作者指定、權限、升級與列表查詢量的回歸。"""
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import patch

from django.apps import apps
from django.contrib.auth import get_user_model
from django.contrib.staticfiles import finders
from django.core.cache import cache
from django.db import connection
from django.template.loader import render_to_string
from django.test import Client, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from books.testing import publish_chapters
from core.models import SiteText
from core.testing import lock_conflict

from .covers import COVER_ARTS, COVER_BY_KEY, random_cover_key
from .duplication import duplicate_book
from .following import _book_cards
from .models import Book, Chapter, Genre
from .publication import publication_context


class BookCoverTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.author = User.objects.create_user(username="cover-author", birth_date="1990-01-01")
        cls.other = User.objects.create_user(username="cover-other", birth_date="1990-01-01", is_staff=True)
        cls.book = Book.objects.create(
            owner=cls.author, title="封面測試作品", default_cover_key="forest", is_public=True,
        )
        cls.chapter = publish_chapters(Chapter.objects.create(book=cls.book, status=Chapter.Status.DONE, content="原有正文"))

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.url = reverse("books:book_cover", args=[self.book.pk])

    def login(self):
        self.client.force_login(self.author)

    def test_new_books_draw_independently_and_keep_their_default_after_reload(self):
        with patch("books.covers.choice", side_effect=["space", "moon"]) as draw:
            first = Book.objects.create(owner=self.author, title="第一本")
            second = Book.objects.create(owner=self.author, title="第二本")
            for book, expected in ((first, "space"), (second, "moon")):
                book.refresh_from_db()
                self.assertEqual(book.cover_art.key, expected)
                book.title += "修訂"
                book.save(update_fields=["title"])
                book.refresh_from_db()
                self.assertEqual(book.cover_art.key, expected)
            self.assertEqual(draw.call_count, 2)

    def test_manual_cover_wins_and_unknown_keys_fall_back_to_safe_art(self):
        book = Book(owner=self.author, cover_key="rose", default_cover_key="sea")
        self.assertEqual(book.cover_art.key, "rose")
        book.cover_key = "https://example.com/arbitrary.jpg"
        self.assertEqual(book.cover_art.key, "sea")
        book.default_cover_key = "../../secret"
        self.assertEqual(book.cover_art.key, "forest")

    def test_get_is_read_only_and_has_all_native_radio_choices(self):
        self.login()
        with patch("books.covers.choice", side_effect=AssertionError("閱讀不可重新抽選")):
            response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="cover_key"', count=len(COVER_ARTS) + 1)
        self.assertContains(response, 'name="csrfmiddlewaretoken"')
        self.assertContains(response, 'id="cover-auto" checked')
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.book.refresh_from_db()
        self.assertEqual(self.book.default_cover_key, "forest")
        self.assertEqual(self.book.cover_key, "")

    def test_only_owner_can_read_or_save_even_if_other_member_is_staff(self):
        self.assertEqual(self.client.get(self.url).status_code, 302)
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertEqual(self.client.post(self.url, {"action": "save", "cover_key": "rose"}).status_code, 404)
        self.book.refresh_from_db()
        self.assertEqual(self.book.cover_key, "")

    def test_age_restriction_also_applies_to_owner(self):
        genre = Genre.objects.create(name="封面限制級", is_age_restricted=True)
        book = Book.objects.create(owner=self.author, title="限制級封面", genre=genre)
        self.author.birth_date = "2010-01-01"
        self.author.save(update_fields=["birth_date"])
        self.login()
        url = reverse("books:book_cover", args=[book.pk])
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.client.post(url, {"action": "shuffle"}).status_code, 403)

    def test_native_post_requires_csrf_and_saves_with_valid_token(self):
        secure = Client(enforce_csrf_checks=True)
        secure.force_login(self.author)
        self.assertEqual(secure.post(self.url, {"action": "save", "cover_key": "rose"}).status_code, 403)
        response = secure.get(self.url)
        token = str(response.context["csrf_token"])
        self.assertEqual(secure.post(self.url, {
            "action": "save", "cover_key": "rose", "csrfmiddlewaretoken": token,
        }).status_code, 302)
        self.book.refresh_from_db()
        self.assertEqual(self.book.cover_key, "rose")

    def test_manual_selection_preserves_default_timestamp_sort_and_chapter_content(self):
        self.login()
        previous = self.book.updated_at
        self.assertRedirects(self.client.post(self.url, {"action": "save", "cover_key": "moon"}), self.url)
        self.book.refresh_from_db()
        self.assertEqual(self.book.cover_key, "moon")
        self.assertEqual(self.book.default_cover_key, "forest")
        self.assertEqual(self.book.updated_at, previous)
        self.assertEqual(self.book.sort_order, 0)
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.content, "原有正文")

    def test_returning_to_automatic_restores_saved_default_without_drawing_again(self):
        self.book.cover_key = "rose"
        self.book.save(update_fields=["cover_key"])
        self.login()
        with patch("books.covers.choice", side_effect=AssertionError("不應重新抽選")):
            response = self.client.post(self.url, {"action": "save", "cover_key": ""})
        self.assertEqual(response.status_code, 302)
        self.book.refresh_from_db()
        self.assertEqual(self.book.cover_key, "")
        self.assertEqual(self.book.cover_art.key, "forest")

    def test_shuffle_excludes_current_manual_cover_and_persists_new_default(self):
        self.book.cover_key = "rose"
        self.book.save(update_fields=["cover_key"])
        self.login()
        with patch("books.covers.choice", return_value="space") as draw:
            response = self.client.post(self.url, {"action": "shuffle", "cover_key": "rose"})
        self.assertEqual(response.status_code, 302)
        self.assertNotIn("rose", draw.call_args.args[0])
        self.book.refresh_from_db()
        self.assertEqual(self.book.cover_key, "")
        self.assertEqual(self.book.default_cover_key, "space")
        self.assertEqual(Book.objects.get(pk=self.book.pk).cover_art.key, "space")

    def test_random_pool_includes_all_other_art(self):
        with patch("books.covers.choice", return_value="moon") as draw:
            self.assertEqual(random_cover_key(exclude="forest"), "moon")
        self.assertEqual(set(draw.call_args.args[0]), set(COVER_BY_KEY) - {"forest"})

    def test_invalid_selection_or_action_does_not_modify_saved_cover(self):
        self.login()
        for data in (
            {"action": "save", "cover_key": "../../secret"},
            {"action": "save", "cover_key": "https://example.com/cover.jpg"},
            {"action": "save", "cover_key": '<script>alert("x")</script>'},
            {"action": "delete", "cover_key": "rose"},
            {"cover_key": "rose"},
        ):
            with self.subTest(data=data):
                response = self.client.post(self.url, data)
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.context["form"].errors)
                self.assertNotContains(response, '<script>alert("x")</script>')
                self.book.refresh_from_db()
                self.assertEqual(self.book.cover_key, "")
                self.assertEqual(self.book.default_cover_key, "forest")

    def test_busy_database_preserves_cover_and_bound_selection(self):
        self.login()
        with patch("books.cover_views.Book.save", side_effect=lock_conflict()):
            response = self.client.post(self.url, {"action": "save", "cover_key": "rose"})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.context["form"]["cover_key"].value(), "rose")
        self.assertEqual(response.context["book"].cover_art.key, "forest")
        self.book.refresh_from_db()
        self.assertEqual(self.book.cover_key, "")

    def test_existing_book_autosave_does_not_overwrite_manual_cover(self):
        self.book.cover_key = "bamboo"
        self.book.save(update_fields=["cover_key"])
        self.login()
        response = self.client.patch(reverse("api:book", args=[self.book.pk]),
                                     {"title": "改書名"}, content_type="application/json")
        self.assertEqual(response.status_code, 200)
        self.book.refresh_from_db()
        self.assertEqual(self.book.title, "改書名")
        self.assertEqual(self.book.cover_key, "bamboo")

    def test_private_copy_preserves_manual_choice_and_draws_its_own_default(self):
        self.book.cover_key = "whale"
        self.book.save(update_fields=["cover_key"])
        with patch("books.covers.choice", return_value="mountain"):
            copied = duplicate_book(self.book)
        self.assertFalse(copied.is_public)
        self.assertEqual(copied.cover_art.key, "whale")
        self.assertEqual(copied.default_cover_key, "mountain")
        self.book.cover_key = ""
        self.book.save(update_fields=["cover_key"])
        with patch("books.covers.choice", return_value="train"):
            copied = duplicate_book(self.book)
        self.assertEqual(copied.cover_art.key, "train")
        self.assertEqual(copied.cover_key, "")

    def test_shared_cover_is_consistent_on_public_and_author_pages(self):
        self.book.cover_key = "cranes"
        self.book.save(update_fields=["cover_key"])
        urls = [
            reverse("books:home"), reverse("books:shelf"),
            reverse("books:book_detail", args=[self.book.pk]),
            reverse("books:author_detail", args=[self.author.pk]),
        ]
        self.login()
        urls.append(reverse("books:my_books"))
        for url in urls:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertContains(response, 'data-cover-key="cranes"')
                self.assertContains(response, "images/editorial/cover-cranes.webp")

    def test_book_card_cover_queries_stay_constant_when_catalog_grows(self):
        def rendered_covers():
            with CaptureQueriesContext(connection) as queries:
                covers = [render_to_string("partials/book_cover.html", {"book": book})
                          for book in _book_cards(Book.objects.filter(owner=self.author))]
            return len(queries), covers

        count, _ = rendered_covers()
        for n in range(6):
            Book.objects.create(owner=self.author, title=f"更多封面 {n}", cover_key="snow")
        bigger_count, covers = rendered_covers()
        self.assertEqual(count, 1)
        self.assertEqual(bigger_count, 1)
        self.assertEqual(len(covers), 7)
        self.assertEqual(sum('data-cover-key="snow"' in cover for cover in covers), 6)
        with self.assertNumQueries(2):
            context = publication_context(self.book.pk)
            self.assertEqual(context["book"].cover_art.key, "forest")

    def test_all_catalog_art_has_a_local_asset_and_editable_label(self):
        self.assertEqual(len(COVER_ARTS), len(COVER_BY_KEY))
        self.assertGreaterEqual(len(COVER_ARTS), 24)
        from core.defaults import DEFAULT_SITE_TEXTS
        for art in COVER_ARTS:
            with self.subTest(key=art.key):
                self.assertIsNotNone(finders.find(art.static_path))
                self.assertIsNotNone(finders.find(art.thumbnail_path))
                self.assertIsNotNone(finders.find(art.medium_path))
                self.assertIn(art.text_key, DEFAULT_SITE_TEXTS)

    def test_upgrade_assigns_each_legacy_book_independently_without_reassigning_existing_keys(self):
        migration = import_module("books.migrations.0019_book_cover_library")
        first = Book.objects.create(owner=self.author, title="舊作品一", default_cover_key="")
        second = Book.objects.create(owner=self.author, title="舊作品二", default_cover_key="")
        with patch.object(migration, "choice", side_effect=["sea", "city"]) as draw:
            migration.assign_covers(apps, SimpleNamespace(connection=connection))
        self.assertEqual(draw.call_count, 2)
        first.refresh_from_db()
        second.refresh_from_db()
        self.book.refresh_from_db()
        self.assertEqual(first.default_cover_key, "sea")
        self.assertEqual(second.default_cover_key, "city")
        self.assertEqual(self.book.default_cover_key, "forest")
        self.assertEqual(self.book.title, "封面測試作品")
        with patch.object(migration, "choice", side_effect=AssertionError("不得重抽")):
            migration.assign_covers(apps, SimpleNamespace(connection=connection))

    def test_cover_text_migration_preserves_existing_custom_copy(self):
        migration = import_module("core.migrations.0060_book_cover_texts")
        SiteText.objects.update_or_create(key="cover.title", defaults={"text": "自訂封面標題"})
        SiteText.objects.filter(key="cover.shuffle").delete()
        migration.seed_texts(apps, SimpleNamespace(connection=connection))
        self.assertEqual(SiteText.objects.get(key="cover.title").text, "自訂封面標題")
        self.assertEqual(SiteText.objects.get(key="cover.shuffle").text, "換一張隨機封面")
