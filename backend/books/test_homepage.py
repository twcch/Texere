"""首頁書列的有界查詢、真實排序、年齡與公開權限。"""
from datetime import timedelta
from importlib import import_module

from django.apps import apps
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.core.cache import cache
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from books.testing import publish_chapters
from core.models import SiteText

from .homepage import home_collections
from .models import Book, Chapter, Genre


class HomeCollectionsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.author = get_user_model().objects.create_user(username="homepage-author", birth_date="1990-01-01")
        cls.young = get_user_model().objects.create_user(username="homepage-young", birth_date="2020-01-01")
        cls.genre = Genre.objects.create(name="公開分類")
        cls.restricted = Genre.objects.create(name="年齡限制分類", is_age_restricted=True)
        cls.book = Book.objects.create(owner=cls.author, title="公開長篇", genre=cls.genre, is_public=True)
        cls.done = Book.objects.create(owner=cls.author, title="公開完結", genre=cls.genre, is_public=True, is_finished=True)
        cls.private = Book.objects.create(owner=cls.author, title="不可洩漏的私人稿", genre=cls.genre, is_finished=True)
        cls.adult = Book.objects.create(owner=cls.author, title="受限制的公開長篇", genre=cls.restricted, is_public=True, is_finished=True)
        for book, words in [(cls.book, 300), (cls.done, 200), (cls.private, 8000), (cls.adult, 9000)]:
            publish_chapters(Chapter.objects.create(book=book, status=Chapter.Status.DONE, word_count=words, content="不該被首頁讀取的正文"))

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_all_sections_and_genre_counts_apply_visibility_before_selection(self):
        for user in [AnonymousUser(), self.young]:
            context = home_collections(user)
            self.assertEqual({b.pk for b in context["featured"]}, {self.book.pk, self.done.pk})
            self.assertEqual([b.pk for b in context["completed_books"]], [self.done.pk])
            self.assertEqual([b.pk for b in context["long_books"]], [self.book.pk, self.done.pk])
            self.assertEqual([(g.name, g.public_count) for g in context["home_genres"]], [(self.genre.name, 2)])
            self.assertTrue(all(a["book"].pk in {self.book.pk, self.done.pk} for a in context["featured_authors"]))
        response = self.client.get(reverse("books:home"))
        self.assertNotContains(response, self.private.title)
        self.assertNotContains(response, self.adult.title)
        self.assertNotContains(response, self.restricted.name)

    def test_adult_author_still_cannot_publish_private_manuscripts_through_home_sections(self):
        context = home_collections(self.author)
        self.assertIn(self.adult.pk, [b.pk for b in context["long_books"]])
        self.assertNotIn(self.private.pk, [b.pk for b in context["featured"] + context["completed_books"] + context["long_books"]])

    def test_recent_update_includes_done_chapters_but_not_draft_edits(self):
        old = timezone.now() - timedelta(days=3)
        Book.objects.filter(pk__in=[self.book.pk, self.done.pk]).update(updated_at=old)
        Chapter.objects.filter(book=self.done).update(updated_at=old, published_at=old)
        Chapter.objects.create(book=self.done, order=2, status=Chapter.Status.DRAFT, word_count=99999)
        self.assertEqual(home_collections(AnonymousUser())["featured"][0].pk, self.book.pk)

    def test_long_list_uses_only_finished_chapter_words_and_has_stable_ties(self):
        Chapter.objects.filter(book=self.done).update(word_count=300, published_word_count=300)
        Chapter.objects.create(book=self.book, order=2, status=Chapter.Status.DRAFT, word_count=99999)
        self.assertEqual([b.pk for b in home_collections(AnonymousUser())["long_books"]], [self.done.pk, self.book.pk])

    def test_a_published_chapter_without_words_is_listed_but_never_a_long_read(self):
        book = Book.objects.create(owner=self.author, title="只有空白章節", genre=self.genre, is_public=True)
        publish_chapters(Chapter.objects.create(book=book, status=Chapter.Status.DONE, word_count=0))
        context = home_collections(AnonymousUser())
        self.assertIn(book.pk, [b.pk for b in context["featured"]])
        self.assertNotIn(book.pk, [b.pk for b in context["long_books"]])

    def test_query_count_and_limits_remain_constant_when_catalog_grows(self):
        def capture():
            with CaptureQueriesContext(connection) as queries:
                context = home_collections(AnonymousUser())
            self.assertTrue(all('"books_chapter"."content"' not in q["sql"] for q in queries))
            return len(queries), context
        before, _ = capture()
        for n in range(35):
            book = Book.objects.create(owner=self.author, title=f"新故事 {n}", genre=self.genre, is_public=True, is_finished=True)
            publish_chapters(Chapter.objects.create(book=book, status=Chapter.Status.DONE, word_count=400 + n))
        after, context = capture()
        self.assertEqual((before, after), (4, 4))
        self.assertEqual([len(context[key]) for key in ["featured", "completed_books", "long_books"]], [8, 8, 5])
        self.assertEqual(context["home_genres"][0].public_count, 37)

    def test_platform_migration_preserves_custom_text_and_restores_missing_key(self):
        SiteText.objects.filter(key="platform.hero_title").update(text="自訂主標題", description="自訂說明")
        SiteText.objects.filter(key="catalog.word_count").delete()
        migration = import_module("core.migrations.0050_platform_ui_texts")
        migration.seed_texts(apps, type("Editor", (), {"connection": connection})())
        row = SiteText.objects.get(key="platform.hero_title")
        self.assertEqual((row.text, row.description), ("自訂主標題", "自訂說明"))
        self.assertTrue(SiteText.objects.filter(key="catalog.word_count").exists())
