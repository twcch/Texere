"""自訂書單的公開範圍、會員隔離、重送及有界查詢。"""
import re

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test import Client, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from books.testing import publish_chapters

from .list_models import ReadingList, ReadingListItem
from .models import Book, Chapter, Genre
from .reader_models import BookBookmark


class ReadingListTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model()
        cls.author = users.objects.create_user(username="list-author", birth_date="1990-01-01")
        cls.member = users.objects.create_user(username="list-member", birth_date="1990-01-01")
        cls.young = users.objects.create_user(username="list-young", birth_date="2010-01-01", is_staff=True)
        cls.public = Book.objects.create(owner=cls.author, title="可分享作品", is_public=True)
        cls.private = Book.objects.create(owner=cls.member, title="PRIVATE_LIST_SECRET")
        cls.restricted = Book.objects.create(owner=cls.author, title="AGE_LIST_SECRET", is_public=True,
                                           genre=Genre.objects.create(name="限制級書單", is_age_restricted=True))
        cls.draft = Book.objects.create(owner=cls.author, title="DRAFT_LIST_SECRET", is_public=True)
        for book in [cls.public, cls.private, cls.restricted]:
            publish_chapters(Chapter.objects.create(book=book, status=Chapter.Status.DONE, content="BODY_NEVER_IN_LIST"))
        cls.list = ReadingList.objects.create(user=cls.member, title="書單 <script>escaped</script>")
        cls.shared = ReadingList.objects.create(user=cls.member, title="公開書單", is_public=True)
        for book in [cls.public, cls.private, cls.restricted, cls.draft]:
            ReadingListItem.objects.create(reading_list=cls.shared, book=book)

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def detail(self, reading_list=None):
        return reverse("books:reading_list", args=[(reading_list or self.list).pk])

    def test_private_list_is_owner_only_and_public_list_rechecks_every_item(self):
        self.assertEqual(self.client.get(self.detail()).status_code, 404)
        for viewer in [None, self.young, self.author]:
            self.client.force_login(viewer) if viewer else self.client.logout()
            response = self.client.get(self.detail(self.shared))
            self.assertContains(response, self.public.title)
            self.assertNotContains(response, self.private.title)
            self.assertNotContains(response, self.draft.title)
            self.assertNotContains(response, "BODY_NEVER_IN_LIST")
            if viewer == self.author:
                self.assertContains(response, self.restricted.title)
            else:
                self.assertNotContains(response, self.restricted.title)
        self.client.force_login(self.member)
        response = self.client.get(self.detail(self.shared))
        self.assertContains(response, self.private.title)
        self.assertContains(response, self.restricted.title)
        Book.objects.filter(pk=self.public.pk).update(is_public=False)
        self.client.logout()
        self.assertNotContains(self.client.get(self.detail(self.shared)), self.public.title)

    def test_create_is_private_by_default_ignores_injected_owner_and_keeps_overlong_input(self):
        self.client.force_login(self.member)
        url = reverse("books:reading_lists")
        response = self.client.post(url, {"title": "新的主題", "user": self.author.pk})
        self.assertEqual(response.status_code, 302)
        entry = ReadingList.objects.get(title="新的主題")
        self.assertEqual(entry.user, self.member)
        self.assertFalse(entry.is_public)
        raw = "長" * 81
        response = self.client.post(url, {"title": raw, "description": "保留我的草稿"})
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, raw, status_code=400)
        self.assertContains(response, "保留我的草稿", status_code=400)
        self.assertEqual(ReadingList.objects.filter(title=raw).count(), 0)

    def test_member_writes_require_csrf_post_and_ownership(self):
        url = reverse("books:reading_list_add", args=[self.list.pk])
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.member)
        self.assertEqual(client.post(url, {"book_id": self.public.pk}).status_code, 403)
        self.client.force_login(self.author)
        self.assertEqual(self.client.post(url, {"book_id": self.public.pk}).status_code, 404)
        self.client.force_login(self.member)
        self.assertEqual(self.client.get(url).status_code, 405)
        for name in ["reading_list_edit", "reading_list_delete"]:
            self.client.force_login(self.author)
            response = self.client.post(reverse("books:" + name, args=[self.list.pk]), {"confirm": "1"})
            self.assertEqual(response.status_code, 404)

    def test_add_is_idempotent_rejects_invalid_private_draft_and_age_resources(self):
        self.client.force_login(self.member)
        url = reverse("books:reading_list_add", args=[self.list.pk])
        for _ in range(2):
            self.assertEqual(self.client.post(url, {"book_id": self.public.pk}).status_code, 302)
        self.assertEqual(self.list.items.count(), 1)
        for value in [self.draft.pk, "not-an-id", 2**64]:
            self.assertEqual(self.client.post(url, {"book_id": value}).status_code, 404)
        self.client.force_login(self.young)
        young_list = ReadingList.objects.create(user=self.young, title="年輕讀者")
        self.assertEqual(self.client.post(reverse("books:reading_list_add", args=[young_list.pk]),
                                         {"book_id": self.restricted.pk}).status_code, 403)
        self.assertEqual(young_list.items.count(), 0)
        self.assertEqual(self.client.post(reverse("books:reading_list_add", args=[young_list.pk]),
                                         {"book_id": self.private.pk}).status_code, 404)

    def test_list_limit_preserves_items_and_deletion_does_not_delete_books_or_bookmarks(self):
        self.client.force_login(self.member)
        books = Book.objects.bulk_create([Book(owner=self.author, title=f"清單作品 {i}", is_public=True) for i in range(100)])
        ReadingListItem.objects.bulk_create([ReadingListItem(reading_list=self.list, book=book) for book in books])
        self.client.post(reverse("books:reading_list_add", args=[self.list.pk]), {"book_id": self.public.pk})
        self.assertEqual(self.list.items.count(), 100)
        BookBookmark.objects.create(user=self.member, book=self.public)
        url = reverse("books:reading_list_delete", args=[self.list.pk])
        self.client.post(url)
        self.assertTrue(ReadingList.objects.filter(pk=self.list.pk).exists())
        self.client.post(url, {"confirm": "1"})
        self.assertFalse(ReadingList.objects.filter(pk=self.list.pk).exists())
        self.assertTrue(Book.objects.filter(pk=self.public.pk).exists())
        self.assertTrue(BookBookmark.objects.filter(user=self.member, book=self.public).exists())

    def test_rendering_paginates_and_queries_do_not_grow_with_books(self):
        url = self.detail(self.shared)
        self.client.get(url)
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(url)
        before = len(queries)
        books = Book.objects.bulk_create([Book(owner=self.author, title=f"批次作品 {i}", is_public=True) for i in range(40)])
        publish_chapters(Chapter.objects.bulk_create([Chapter(book=book, status=Chapter.Status.DONE, content="正文不讀取") for book in books]))
        ReadingListItem.objects.bulk_create([ReadingListItem(reading_list=self.shared, book=book) for book in books])
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(url)
        self.assertEqual(before, len(queries))
        self.assertEqual(len(response.context["list_books"]), 12)
        self.assertEqual(response.context["page_obj"].paginator.count, 41)
        self.assertIn("noindex", response.headers["X-Robots-Tag"])
        self.assertContains(response, "return_to=")

    def test_invisible_items_can_be_cleaned_without_exposing_titles_or_blocking_new_books(self):
        self.client.force_login(self.member)
        books = Book.objects.bulk_create([Book(owner=self.author, title=f"PRIVATE_UNAVAILABLE_{i}") for i in range(100)])
        ReadingListItem.objects.bulk_create([ReadingListItem(reading_list=self.list, book=book) for book in books])
        response = self.client.get(self.detail())
        self.assertEqual(response.context["unavailable_count"], 100)
        self.assertNotContains(response, "PRIVATE_UNAVAILABLE_")
        url = reverse("books:reading_list_clean", args=[self.list.pk])
        self.assertEqual(self.client.get(url).status_code, 405)
        self.client.force_login(self.author)
        self.assertEqual(self.client.post(url).status_code, 404)
        self.client.force_login(self.member)
        self.assertRedirects(self.client.post(url), self.detail())
        self.assertEqual(self.list.items.count(), 0)
        self.client.post(reverse("books:reading_list_add", args=[self.list.pk]), {"book_id": self.public.pk})
        self.assertEqual(self.list.items.count(), 1)
        self.assertEqual(Book.objects.filter(pk__in=[book.pk for book in books]).count(), 100)

    def test_public_list_context_does_not_load_prompts_or_member_private_fields(self):
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(self.detail(self.shared))
        for book in response.context["list_books"]:
            self.assertIn("global_prompt", book.get_deferred_fields())
            for field in ["email", "birth_date", "password", "credits"]:
                self.assertIn(field, book.owner.get_deferred_fields())
        for query in queries:
            if '"books_book"' in query["sql"] and '"accounts_user"' in query["sql"]:
                self.assertNotIn('"books_book"."global_prompt"', query["sql"])
                self.assertNotIn('"accounts_user"."password"', query["sql"])

    def test_overlong_description_keeps_the_draft_and_links_the_error_below_the_field(self):
        self.client.force_login(self.member)
        draft = "說" * 501
        response = self.client.post(reverse("books:reading_lists"), {"title": "超長說明", "description": draft})
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, draft, status_code=400)
        self.assertFalse(ReadingList.objects.filter(title="超長說明").exists())
        html = response.content.decode()
        textarea = re.search(r'<textarea[^>]*name="description"[^>]*>', html).group(0)
        self.assertIn('data-char-limit="500"', textarea)
        self.assertNotIn("maxlength", textarea, "pasting must not cut the description")
        self.assertIn('aria-describedby="id_description_error"', textarea)
        self.assertLess(html.index('name="description"'), html.index('id="id_description_error"'))
        self.assertContains(response, "最多可輸入 500 字；原稿已保留", status_code=400)

    def test_crlf_line_breaks_in_the_description_count_once(self):
        self.client.force_login(self.member)
        description = "\r\n".join(["行"] * 250)
        response = self.client.post(reverse("books:reading_lists"), {"title": "換行書單", "description": description})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(ReadingList.objects.get(title="換行書單").description, description.replace("\r\n", "\n"))

    def test_failed_edit_keeps_the_saved_title_in_the_page_header(self):
        self.client.force_login(self.member)
        url = reverse("books:reading_list_edit", args=[self.shared.pk])
        response = self.client.post(url, {"title": "未儲存的新名稱", "description": "說" * 501, "is_public": "on"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.context["reading_list"].title, "公開書單")
        self.assertEqual(response.context["list_form"]["title"].value(), "未儲存的新名稱")
        self.assertContains(response, f'{self.detail(self.shared)}">公開書單</a>', status_code=400)
        self.shared.refresh_from_db()
        self.assertEqual(self.shared.title, "公開書單")

    def test_create_form_opts_into_the_submit_lock_and_unsaved_guard(self):
        self.client.force_login(self.member)
        html = self.client.get(reverse("books:reading_lists")).content.decode()
        form = re.search(r'<form[^>]*data-form-assist[^>]*>', html).group(0)
        self.assertIn("data-unsaved-guard", form)
        self.assertIn("data-submit-lock", form)
