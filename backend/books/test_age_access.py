"""18 禁分類的伺服器年齡邊界；登入、作者與管理員權限均不能略過。"""
from datetime import date
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import patch

from django.apps import apps
from django.contrib import admin
from django.contrib.auth.models import AnonymousUser
from django.core.cache import cache
from django.db import connection, transaction
from django.test import RequestFactory, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.models import User
from books.testing import publish_chapters

from .age_access import AgeRestricted, book_access_reason, enforce_book_access
from .models import Book, Chapter, Character, Genre, Prop
from .recap_models import ChapterRecap
from .sample_models import StyleSample
from .utils import own_book


class AgeAccessTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.author = User.objects.create_user(username="adult-author", birth_date=date(1993, 12, 18))
        cls.adult = User.objects.create_user(username="exactly-twenty", birth_date=date(2006, 9, 30))
        cls.young = User.objects.create_user(username="twenty-tomorrow", birth_date=date(2006, 10, 1))
        cls.unknown = User.objects.create_user(username="birthday-unknown")
        cls.genre = Genre.objects.create(name="18 禁")
        cls.regular = Book.objects.create(owner=cls.author, title="普通作品", is_public=True)
        cls.book = Book.objects.create(
            owner=cls.author, title="RESTRICTED_BOOK_TITLE", blurb="RESTRICTED_BLURB",
            genre=cls.genre, is_public=True,
        )
        cls.chapter = publish_chapters(Chapter.objects.create(
            book=cls.book, title="RESTRICTED_CHAPTER_TITLE", status=Chapter.Status.DONE,
            content="RESTRICTED_CONTENT_START\nRESTRICTED_CONTENT_END", prompt="RESTRICTED_PROMPT",
        ))
        cls.character = Character.objects.create(book=cls.book, name="RESTRICTED_CHARACTER")
        cls.prop = Prop.objects.create(book=cls.book, name="RESTRICTED_PROP")

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        localdate = patch("accounts.models.timezone.localdate", return_value=date(2026, 9, 30))
        localdate.start()
        self.addCleanup(localdate.stop)

    def assertNoRestrictedContent(self, response):
        for text in (self.book.title, self.book.blurb, self.chapter.title,
                     self.chapter.content, self.chapter.prompt, self.character.name, self.prop.name):
            self.assertNotContains(response, text, status_code=response.status_code)


class RestrictedGenreTests(AgeAccessTestCase):
    def test_named_and_flagged_genres_enforce_twenty_even_after_bulk_import(self):
        flag = Genre.objects.create(name="限制級分類", is_age_restricted=True)
        imported = Genre(name="\u300018\t禁\u3000")
        Genre.objects.bulk_create([imported])
        variants = [self.genre, flag, imported]
        for genre in variants:
            with self.subTest(genre=genre.name):
                book = Book.objects.create(owner=self.author, title=genre.name, genre=genre)
                self.assertEqual(book_access_reason(book, self.young), "underage")
                self.assertIsNone(book_access_reason(book, self.adult))
                self.assertFalse(Book.objects.for_age(self.young).filter(pk=book.pk).exists())
                self.assertFalse(Genre.objects.for_age(self.young).filter(pk=genre.pk).exists())
        self.assertTrue(self.genre.is_age_restricted)
        self.genre.is_age_restricted = False
        self.genre.save(update_fields=["is_age_restricted"])
        self.genre.refresh_from_db()
        self.assertTrue(self.genre.is_age_restricted)

    def test_migration_only_marks_existing_normalized_18_genres(self):
        ordinary = Genre.objects.create(name="一般分類")
        flagged = Genre.objects.create(name="自行限制", is_age_restricted=True)
        Genre.objects.filter(pk=self.genre.pk).update(is_age_restricted=False)
        migration = import_module("books.migrations.0013_genre_age_restriction")
        migration.restrict_existing_genres(apps, SimpleNamespace(connection=connection))
        for genre, expected in ((self.genre, True), (ordinary, False), (flagged, True)):
            genre.refresh_from_db()
            self.assertEqual(genre.is_age_restricted, expected)

    def test_missing_birthday_and_anonymous_have_no_access_but_regular_books_do(self):
        for user, reason in ((AnonymousUser(), "login"), (self.unknown, "birth_date"), (self.young, "underage")):
            with self.subTest(reason=reason):
                self.assertEqual(book_access_reason(self.book, user), reason)
                with self.assertRaises(AgeRestricted):
                    enforce_book_access(self.book, user)
                self.assertIsNone(book_access_reason(self.regular, user))
                self.assertEqual(list(Book.objects.for_age(user)), [self.regular])


class RestrictedReaderTests(AgeAccessTestCase):
    def test_anonymous_and_under_twenty_receive_no_content_or_preview(self):
        for user in (None, self.young):
            if user:
                self.client.force_login(user)
            for route, args in (("books:reader", [self.book.pk]), ("books:reader_chapter", [self.book.pk, 1])):
                with self.subTest(user=user, route=route), CaptureQueriesContext(connection) as queries:
                    response = self.client.get(reverse(route, args=args))
                self.assertEqual(response.status_code, 403)
                self.assertTemplateUsed(response, "books/age_restricted.html")
                self.assertNoRestrictedContent(response)
                self.assertFalse(any('FROM "books_chapter"' in query["sql"] for query in queries))
                self.assertIn("no-store", response["Cache-Control"])

    def test_twentieth_birthday_opens_the_full_published_content(self):
        self.client.force_login(self.adult)
        for route, args in (("books:reader", [self.book.pk]), ("books:reader_chapter", [self.book.pk, 1])):
            with self.subTest(route=route):
                response = self.client.get(reverse(route, args=args))
                self.assertEqual(response.status_code, 200)
                for line in self.chapter.content.splitlines():
                    self.assertContains(response, line)
                self.assertNotContains(response, self.chapter.prompt)

    def test_shelves_search_and_resume_never_disclose_restricted_metadata(self):
        Book.objects.filter(pk=self.book.pk).update(owner=self.young)
        for user in (None, self.young):
            if user:
                self.client.force_login(user)
            urls = [reverse("books:home"), reverse("books:shelf") + "?q=RESTRICTED"]
            if user:
                urls.append(reverse("books:my_books"))
            for url in urls:
                with self.subTest(user=user, url=url):
                    response = self.client.get(url)
                    self.assertEqual(response.status_code, 200)
                    self.assertNoRestrictedContent(response)
        self.client.force_login(self.adult)
        self.assertContains(self.client.get(reverse("books:shelf")), self.book.title)

    def test_private_book_ownership_still_returns_404_before_age_error(self):
        self.book.is_public = False
        self.book.save()
        self.client.force_login(self.young)
        self.assertEqual(self.client.get(reverse("books:reader", args=[self.book.pk])).status_code, 404)


class RestrictedAuthorTests(AgeAccessTestCase):
    def setUp(self):
        super().setUp()
        Book.objects.filter(pk=self.book.pk).update(owner=self.young)
        self.client.force_login(self.young)

    def test_author_cannot_get_studio_export_or_fulltext_through_direct_urls(self):
        for route, args in (
            ("books:studio", [self.book.pk]),
            ("books:studio_chapter", [self.book.pk, self.chapter.pk]),
            ("books:export_book", [self.book.pk]),
            ("api:book_content", [self.book.pk]),
        ):
            with self.subTest(route=route):
                response = self.client.get(reverse(route, args=args))
                self.assertEqual(response.status_code, 403)
                self.assertNoRestrictedContent(response)
                if route.startswith("api:"):
                    self.assertEqual(response.json()["error"]["code"], "age_restricted")

    def test_direct_child_apis_are_blocked_before_modification(self):
        for route, obj, data in (
            ("api:chapter", self.chapter, {"content": "SHOULD_NOT_BE_SAVED"}),
            ("api:character", self.character, {"name": "SHOULD_NOT_BE_SAVED"}),
            ("api:prop", self.prop, {"name": "SHOULD_NOT_BE_SAVED"}),
        ):
            with self.subTest(route=route):
                response = self.client.patch(
                    reverse(route, args=[self.book.pk, obj.pk]), data, content_type="application/json",
                )
                self.assertEqual(response.status_code, 403)
                self.assertEqual(response.json()["error"]["code"], "age_restricted")
                self.assertNoRestrictedContent(response)
        self.chapter.refresh_from_db()
        self.character.refresh_from_db()
        self.prop.refresh_from_db()
        self.assertIn("RESTRICTED_CONTENT", self.chapter.content)
        self.assertEqual(self.character.name, "RESTRICTED_CHARACTER")
        self.assertEqual(self.prop.name, "RESTRICTED_PROP")

    def test_foreign_author_content_still_returns_404(self):
        self.client.force_login(self.adult)
        response = self.client.get(reverse("api:book_content", args=[self.book.pk]))
        self.assertEqual(response.status_code, 404)

    def test_underage_cannot_create_restricted_work_or_choose_restricted_genre(self):
        response = self.client.get(reverse("books:new_book"))
        self.assertNotContains(response, f'value="{self.genre.pk}"')
        before = (Book.objects.count(), Chapter.objects.count())
        response = self.client.post(reverse("books:my_books"), {"title": "禁止建立", "genre": self.genre.pk})
        self.assertEqual(response.status_code, 403)
        self.assertEqual((Book.objects.count(), Chapter.objects.count()), before)


class LockedBookTests(AgeAccessTestCase):
    def test_locking_a_book_does_not_join_the_genre(self):
        """等鎖期間分類可能剛被改成限制級。鎖定的查詢若連分類一起 JOIN，PostgreSQL 等到鎖之後只重讀作品列，
        對不上舊的分類列，book.genre 會變成 None 而略過年齡檢查；所以分類要在鎖到之後才讀。"""
        request = RequestFactory().get("/")
        request.user = self.author
        with transaction.atomic(), CaptureQueriesContext(connection) as queries:
            book = own_book(request, self.book.pk, lock=True)
        self.assertEqual(book.genre, self.genre)
        locking = [query["sql"] for query in queries if "FOR UPDATE" in query["sql"]]
        self.assertEqual(len(locking), 1)
        self.assertNotIn("JOIN", locking[0])

    def test_saving_reading_progress_does_not_join_the_genre_while_locking(self):
        """會員的閱讀進度也會鎖作品列，原因同上；這裡仍會連到作者（要篩選帳號啟用）。"""
        self.client.force_login(self.adult)
        with CaptureQueriesContext(connection) as queries:
            response = self.client.put(
                reverse("api:reading_progress", args=[self.book.pk]),
                {"chapterId": str(self.chapter.pk), "ratio": 0.4}, content_type="application/json",
            )
        self.assertEqual(response.status_code, 200)
        locking = [query["sql"] for query in queries if 'FOR UPDATE OF "books_book"' in query["sql"]]
        self.assertEqual(len(locking), 1)
        self.assertNotIn("books_genre", locking[0])


class RestrictedAdminTests(AgeAccessTestCase):
    def test_staff_or_superuser_status_does_not_bypass_content_filters(self):
        self.young.is_staff = True
        self.young.is_superuser = True
        self.young.save()
        request = RequestFactory().get("/admin/")
        request.user = self.young
        sample = StyleSample.objects.create(book=self.book, content="RESTRICTED_SAMPLE")
        recap = ChapterRecap.objects.create(chapter=self.chapter, summary="RESTRICTED_RECAP")
        for obj in (self.book, self.chapter, self.character, self.prop, sample, recap):
            with self.subTest(model=type(obj).__name__):
                model_admin = admin.site._registry[type(obj)]
                self.assertFalse(model_admin.get_queryset(request).filter(pk=obj.pk).exists())
        self.client.force_login(self.young)
        response = self.client.get(reverse("books:reader", args=[self.book.pk]))
        self.assertEqual(response.status_code, 403)

    def test_admin_forms_cannot_link_to_restricted_books_chapters_or_genres(self):
        request = RequestFactory().get("/admin/")
        request.user = self.young
        for model in (Book, Chapter, Character, Prop):
            form = admin.site._registry[model].get_form(request)
            for field, obj in (("genre", self.genre), ("book", self.book), ("chapters", self.chapter)):
                if field in form.base_fields:
                    with self.subTest(model=model.__name__, field=field):
                        self.assertFalse(form.base_fields[field].queryset.filter(pk=obj.pk).exists())
