"""本機續讀所需的目錄資料維持原有閱讀授權與完成章次規則。"""
from html.parser import HTMLParser

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from books.testing import publish_chapters

from .models import Book, Chapter, Genre


class ReadingAttributes(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.root = {}
        self.chapters = {}
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if "data-reading-progress" in values:
            self.root = values
        if "data-reading-chapter" in values:
            self.chapters[values["data-reading-chapter"]] = values["href"]


class ReadingProgressPageTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.author = get_user_model().objects.create_user(birth_date="1990-01-01", username="progress-author")
        cls.reader = get_user_model().objects.create_user(birth_date="1990-01-01", username="progress-reader")
        cls.book = Book.objects.create(owner=cls.author, title="續讀測試", is_public=True)
        cls.first = publish_chapters(Chapter.objects.create(
            book=cls.book, order=1, title="第一段旅程", content="公開的第一章。",
            status=Chapter.Status.DONE,
        ))
        cls.draft = Chapter.objects.create(
            book=cls.book, order=2, title="未完成的機密章名", content="尚未完成的機密正文",
        )
        cls.last = publish_chapters(Chapter.objects.create(
            book=cls.book, order=3, title="第二段旅程", content="公開的第二章。",
            status=Chapter.Status.DONE,
        ))

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def page(self, order=None, **query):
        url = reverse("books:reader", args=[self.book.pk]) if order is None else reverse(
            "books:reader_chapter", args=[self.book.pk, order],
        )
        response = self.client.get(url, query)
        return response, ReadingAttributes(response.content.decode())

    def test_entry_and_shared_chapter_expose_identity_without_changing_the_requested_chapter(self):
        response, markup = self.page()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(markup.root["data-reading-user"], "anonymous")
        self.assertEqual(markup.root["data-reading-book"], str(self.book.pk))
        self.assertEqual(markup.root["data-reading-current"], str(self.first.pk))
        self.assertEqual(markup.root["data-reading-explicit"], "false")
        self.assertContains(response, "js/reading-progress.js")
        response, markup = self.page(2)
        self.assertEqual(markup.root["data-reading-current"], str(self.last.pk))
        self.assertEqual(markup.root["data-reading-explicit"], "true")
        self.assertContains(response, self.last.content)
        self.assertNotContains(response, self.first.content)

    def test_ids_follow_current_completed_chapter_order_and_exclude_drafts(self):
        response, markup = self.page()
        self.assertEqual(markup.chapters, {
            str(self.first.pk): reverse("books:reader_chapter", args=[self.book.pk, 1]),
            str(self.last.pk): reverse("books:reader_chapter", args=[self.book.pk, 2]),
        })
        self.assertNotContains(response, self.draft.title)
        self.assertNotContains(response, self.draft.content)
        Chapter.objects.filter(pk=self.first.pk).update(order=4)
        response, markup = self.page()
        self.assertEqual(markup.chapters[str(self.last.pk)], reverse(
            "books:reader_chapter", args=[self.book.pk, 1],
        ))
        self.assertEqual(markup.root["data-reading-current"], str(self.last.pk))
        Chapter.objects.filter(pk=self.first.pk).delete()
        _, markup = self.page()
        self.assertNotIn(str(self.first.pk), markup.chapters)

    def test_member_and_owner_receive_separate_storage_identity_and_owner_return_links(self):
        for user in (self.author, self.reader):
            self.client.force_login(user)
            _, markup = self.page(**{"from": "mine"})
            self.assertEqual(markup.root["data-reading-user"], str(user.pk))
            expected = reverse("books:reader_chapter", args=[self.book.pk, 1])
            if user == self.author:
                expected += "?from=mine"
            self.assertEqual(markup.chapters[str(self.first.pk)], expected)

    def test_progress_metadata_uses_only_the_published_snapshot_and_rechecks_age(self):
        secret = "RESUME_MUST_NOT_EXPOSE_UNPUBLISHED_DRAFT"
        Chapter.objects.filter(pk=self.first.pk).update(
            title="未發布的新章名" + secret, content="頭" * 1000 + secret + "尾" * 1000,
        )
        for user in (None, self.reader, self.author):
            if user:
                self.client.force_login(user)
            else:
                self.client.logout()
            response, markup = self.page()
            self.assertEqual(markup.root["data-reading-current"], str(self.first.pk))
            self.assertEqual(set(markup.chapters), {str(self.first.pk), str(self.last.pk)})
            self.assertContains(response, self.first.content)
            self.assertNotContains(response, secret)
        # 限制級作品對未滿 20 歲的會員不輸出任何續讀資料。
        genre = Genre.objects.create(name="續讀限制級", is_age_restricted=True)
        Book.objects.filter(pk=self.book.pk).update(genre=genre)
        get_user_model().objects.filter(pk=self.reader.pk).update(birth_date="2015-01-01")
        for user in (None, self.reader):
            if user:
                self.client.force_login(user)
            else:
                self.client.logout()
            response, markup = self.page()
            self.assertEqual(response.status_code, 403)
            self.assertEqual((markup.root, markup.chapters), ({}, {}))
            self.assertNotContains(response, self.first.content, status_code=403)

    def test_private_book_remains_inaccessible_and_empty_books_have_no_resume_controls(self):
        Book.objects.filter(pk=self.book.pk).update(is_public=False)
        for user in (None, self.reader):
            if user:
                self.client.force_login(user)
            response, markup = self.page()
            self.assertEqual(response.status_code, 404)
            self.assertEqual(markup.root, {})
        self.client.force_login(self.author)
        response, _ = self.page()
        self.assertEqual(response.status_code, 200)
        Chapter.objects.filter(book=self.book).delete()
        response, markup = self.page()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(markup.root["data-reading-current"], "")
        self.assertNotContains(response, "data-reading-resume-link")
