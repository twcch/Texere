"""公開作品介紹的匿名出版範圍、目錄連結與固定查詢量。"""

from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.http import Http404
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from books.testing import publish_chapters

from .models import Book, Chapter, Genre
from .publication import publication_context
from .templatetags.publication import public_overview_url


class PublicationLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.anchor_depth = 0
        self.nested_anchor = False

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.nested_anchor |= bool(self.anchor_depth)
            self.anchor_depth += 1
            self.links.append(dict(attrs))

    def handle_endtag(self, tag):
        if tag == "a":
            self.anchor_depth -= 1


class PublicationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.author = get_user_model().objects.create_user(
            username="publication-author", pen_name="海風筆記", birth_date="1990-01-01",
            email="publication-private-email@example.com",
        )
        cls.staff = get_user_model().objects.create_user(
            username="publication-staff", birth_date="1990-01-01", is_staff=True,
        )
        cls.genre = Genre.objects.create(name="作品介紹奇幻")
        cls.restricted_genre = Genre.objects.create(name="作品介紹限制", is_age_restricted=True)
        cls.book = Book.objects.create(
            owner=cls.author, genre=cls.genre, title="港灣的第七封信", is_public=True, is_finished=True,
            blurb="一封來自遠方的信。\n<script>PUBLIC_BLURB</script>",
            global_prompt="PRIVATE_GLOBAL_PROMPT",
        )
        cls.first = publish_chapters(Chapter.objects.create(
            book=cls.book, order=2, title="第一封信", status=Chapter.Status.DONE,
            content="FIRST_CHAPTER_BODY_NOT_LOADED", prompt="PRIVATE_FIRST_PROMPT", word_count=150,
        ))
        cls.second = publish_chapters(Chapter.objects.create(
            book=cls.book, order=7, title="未寄出的回信", status=Chapter.Status.DONE,
            content="SECOND_CHAPTER_BODY_NOT_LOADED", prompt="PRIVATE_SECOND_PROMPT", word_count=250,
        ))
        cls.draft = Chapter.objects.create(
            book=cls.book, order=3, title="PRIVATE_DRAFT_TITLE", status=Chapter.Status.DRAFT,
            content="PRIVATE_DRAFT_BODY", word_count=9999,
        )
        cls.private = Book.objects.create(owner=cls.author, title="PRIVATE_PUBLICATION_TITLE")
        cls.adult = Book.objects.create(
            owner=cls.author, genre=cls.restricted_genre, title="ADULT_PUBLICATION_TITLE", is_public=True,
        )
        cls.empty = Book.objects.create(owner=cls.author, title="EMPTY_PUBLICATION_TITLE", is_public=True)
        for book in [cls.private, cls.adult]:
            publish_chapters(Chapter.objects.create(book=book, status=Chapter.Status.DONE, content="UNAVAILABLE_BODY"))
        Chapter.objects.create(book=cls.empty, title="EMPTY_DRAFT_TITLE", content="ONLY_DRAFT_BODY")

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_anonymous_detail_presents_publication_fields_and_only_done_catalog(self):
        response = self.client.get(reverse("books:book_detail", args=[self.book.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.book.title)
        self.assertContains(response, self.author.pen_name)
        self.assertContains(response, self.genre.name)
        self.assertContains(response, self.first.title)
        self.assertContains(response, self.second.title)
        self.assertEqual(response.context["book"].done_count, 2)
        self.assertEqual(response.context["book"].total_words, 400)
        self.assertTrue(response.context["book"].is_finished)
        self.assertEqual([chapter.pk for chapter in response.context["chapters"]], [self.first.pk, self.second.pk])
        for secret in [
            self.author.email, str(self.author.birth_date), self.book.global_prompt,
            self.first.content, self.first.prompt, self.second.content, self.second.prompt,
            self.draft.title, self.draft.content,
        ]:
            self.assertNotContains(response, secret)
        self.assertContains(response, "&lt;script&gt;PUBLIC_BLURB&lt;/script&gt;")
        self.assertNotContains(response, "<script>PUBLIC_BLURB</script>")
        self.assertIn("global_prompt", response.context["book"].get_deferred_fields())
        self.assertIn("email", response.context["book"].owner.get_deferred_fields())
        for chapter in response.context["chapters"]:
            self.assertEqual((chapter.content, chapter.published_content, chapter.prompt), ("", "", ""))

    def test_catalog_urls_follow_done_sequence_rather_than_storage_order(self):
        context = publication_context(self.book.pk)
        self.assertEqual(context["first_chapter_url"], reverse("books:reader_chapter", args=[self.book.pk, 1]))
        self.assertEqual(
            [(entry["chapter"].pk, entry["index"], entry["url"]) for entry in context["chapter_entries"]],
            [
                (self.first.pk, 1, reverse("books:reader_chapter", args=[self.book.pk, 1])),
                (self.second.pk, 2, reverse("books:reader_chapter", args=[self.book.pk, 2])),
            ],
        )

    def test_private_age_restricted_and_draft_only_are_404_for_every_viewer(self):
        for viewer in [None, self.author, self.staff]:
            if viewer:
                self.client.force_login(viewer)
            else:
                self.client.logout()
            for book in [self.private, self.adult, self.empty]:
                with self.subTest(viewer=getattr(viewer, "username", "anonymous"), book=book.pk):
                    response = self.client.get(reverse("books:book_detail", args=[book.pk]))
                    self.assertEqual(response.status_code, 404)
                    self.assertNotContains(response, book.title, status_code=404)

    def test_legacy_restricted_genre_name_is_never_published(self):
        genre = Genre.objects.create(name=" 1 8 禁 ")
        Genre.objects.filter(pk=genre.pk).update(is_age_restricted=False)
        book = Book.objects.create(owner=self.author, genre=genre, title="LEGACY_ADULT", is_public=True)
        publish_chapters(Chapter.objects.create(book=book, status=Chapter.Status.DONE))
        with self.assertRaises(Http404):
            publication_context(book.pk)

    def test_unclassified_serial_book_has_valid_publication(self):
        Book.objects.filter(pk=self.book.pk).update(genre=None, is_finished=False)
        context = publication_context(self.book.pk)
        self.assertIsNone(context["book"].genre)
        self.assertFalse(context["book"].is_finished)
        response = self.client.get(reverse("books:book_detail", args=[self.book.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'class="tag tag-outline"')

    def test_only_safe_methods_are_accepted(self):
        url = reverse("books:book_detail", args=[self.book.pk])
        self.assertEqual(self.client.head(url).status_code, 200)
        self.assertEqual(self.client.post(url).status_code, 405)

    def test_publication_queries_do_not_grow_with_long_catalog_or_read_private_fields(self):
        def capture():
            with CaptureQueriesContext(connection) as queries:
                context = publication_context(self.book.pk)
                names = [entry["chapter"].title for entry in context["chapter_entries"]]
                _ = context["book"].author_name, context["book"].done_count, context["book"].total_words
                _ = context["book"].is_finished, context["book"].genre.name
            for query in queries:
                for field in [
                    '"books_chapter"."content"', '"books_chapter"."prompt"',
                    '"books_chapter"."published_content"',
                    '"books_book"."global_prompt"', '"accounts_user"."email"',
                    '"accounts_user"."birth_date"',
                ]:
                    self.assertNotIn(field, query["sql"])
            return len(queries), names, context

        before, _, _ = capture()
        publish_chapters(Chapter.objects.bulk_create([
            Chapter(book=self.book, order=10 + index, title=f"公開續章 {index}", status=Chapter.Status.DONE,
                    content="LONG_BODY_NOT_LOADED", word_count=100)
            for index in range(50)
        ]))
        after, names, context = capture()
        self.assertEqual((before, after), (2, 2))
        self.assertEqual(len(names), 52)
        self.assertEqual(context["book"].total_words, 5400)
        self.assertEqual(context["chapter_entries"][-1]["url"], reverse("books:reader_chapter", args=[self.book.pk, 52]))

    def test_shelf_cards_link_to_overview_and_offer_direct_reading_without_nested_anchors(self):
        response = self.client.get(reverse("books:shelf"), {"q": self.book.title})
        parser = PublicationLinks()
        parser.feed(response.content.decode())
        overview = reverse("books:book_detail", args=[self.book.pk])
        self.assertEqual(sum(urlsplit(link.get("href", "")).path == overview for link in parser.links), 2)
        self.assertFalse(parser.nested_anchor)
        read_links = [link for link in parser.links if link.get("class") == "book-card-read"]
        self.assertEqual(len(read_links), 1)
        parsed = urlsplit(read_links[0]["href"])
        self.assertEqual(parsed.path, reverse("books:reader", args=[self.book.pk]))
        self.assertEqual(parse_qs(parsed.query)["return_to"], [response.wsgi_request.get_full_path()])

    def test_empty_or_restricted_cards_and_readers_do_not_link_to_missing_overviews(self):
        self.client.force_login(self.author)
        for book in [self.empty, self.adult]:
            with self.subTest(book=book.pk):
                response = self.client.get(reverse("books:shelf"), {"q": book.title})
                self.assertNotContains(response, reverse("books:book_detail", args=[book.pk]))
                response = self.client.get(reverse("books:reader", args=[book.pk]))
                self.assertEqual(response.status_code, 200)
                self.assertNotContains(response, reverse("books:book_detail", args=[book.pk]))
        response = self.client.get(reverse("books:reader", args=[self.private.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, reverse("books:book_detail", args=[self.private.pk]))

    def test_loaded_catalog_can_build_reader_overview_link_without_an_extra_count_query(self):
        context = publication_context(self.book.pk)
        with self.assertNumQueries(0):
            self.assertEqual(
                public_overview_url(context["book"], context["chapters"]),
                reverse("books:book_detail", args=[self.book.pk]),
            )
        self.assertEqual(public_overview_url(self.private, [self.first]), "")
        self.assertEqual(public_overview_url(self.adult, [self.first]), "")
