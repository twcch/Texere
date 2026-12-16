"""公開閱讀的邊界：讀者只看得到已發布章節，書列與搜尋不帶出正文，閱讀不等於取得作者權限。"""
import json

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from books.testing import publish_chapters

from .models import Book, Chapter


class PublicReaderAccessTests(TestCase):
    secret = "CHAPTER_BODY_MUST_NOT_LEAK_6f7943"

    @classmethod
    def setUpTestData(cls):
        cls.author = User.objects.create_user(birth_date="1990-01-01", username="reader-access-author")
        cls.reader = User.objects.create_user(birth_date="1990-01-01", username="reader-access-reader")
        cls.book = Book.objects.create(owner=cls.author, title="公開閱讀授權測試", is_public=True)
        cls.content = "開頭。" * 100 + "\n\n" + cls.secret + "\n\n" + "結尾。" * 100
        cls.chapter = publish_chapters(Chapter.objects.create(
            book=cls.book, order=1, title="第一章", content=cls.content,
            status=Chapter.Status.DONE, prompt="不應送給讀者的創作提示",
        ))
        cls.other_chapter = publish_chapters(Chapter.objects.create(
            book=cls.book, order=2, title="第二章", content=cls.content, status=Chapter.Status.DONE,
        ))
        cls.draft = Chapter.objects.create(
            book=cls.book, order=3, title="未公開草稿", content="DRAFT_PRIVATE_SECRET", status=Chapter.Status.DRAFT,
        )

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def read(self, order=1):
        return self.client.get(reverse("books:reader_chapter", args=[self.book.pk, order]))

    def test_drafts_and_generating_chapters_are_absent_from_public_reader(self):
        Chapter.objects.create(
            book=self.book, order=4, title="生成中私稿", content="GENERATING_PRIVATE_SECRET",
            status=Chapter.Status.GENERATING,
        )
        response = self.read()
        self.assertEqual([chapter.pk for chapter in response.context["chapters"]],
                         [self.chapter.pk, self.other_chapter.pk])
        self.assertNotContains(response, self.draft.title)
        self.assertNotContains(response, "DRAFT_PRIVATE_SECRET")
        self.assertNotContains(response, "GENERATING_PRIVATE_SECRET")
        self.assertNotContains(response, self.chapter.prompt)
        # reader 的網址是完成章節的目錄位置；第三個位置不存在。
        self.assertEqual(self.read(order=3).status_code, 404)

    def test_public_shelves_and_search_do_not_offer_the_body_as_an_excerpt(self):
        for name in ("books:home", "books:shelf"):
            with self.subTest(page=name):
                self.assertNotContains(self.client.get(reverse(name)), self.secret)
        response = self.client.get(reverse("books:shelf"), {"q": self.secret})
        self.assertEqual(list(response.context["books"]), [])

    def test_readers_never_get_export_edit_studio_or_duplication_rights(self):
        self.client.force_login(self.reader)
        self.assertContains(self.read(), self.secret)
        requests = (
            self.client.get(reverse("api:book_content", args=[self.book.pk])),
            self.client.get(reverse("books:studio_chapter", args=[self.book.pk, self.chapter.pk])),
            self.client.post(reverse("api:book_duplicate", args=[self.book.pk])),
            self.client.patch(
                reverse("api:chapter", args=[self.book.pk, self.chapter.pk]),
                json.dumps({"content": "讀者擅改"}), content_type="application/json",
            ),
        )
        for response in requests:
            self.assertEqual(response.status_code, 404)
            self.assertNotIn(self.secret, response.content.decode())
        self.assertEqual(self.client.get(reverse("api:chapter", args=[self.book.pk, self.chapter.pk])).status_code, 405)
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.content, self.content)
        self.assertEqual(Book.objects.filter(owner=self.reader).count(), 0)

    def test_anonymous_export_and_duplicate_requests_cannot_bypass_login(self):
        for method, url in (
            (self.client.get, reverse("api:book_content", args=[self.book.pk])),
            (self.client.post, reverse("api:book_duplicate", args=[self.book.pk])),
        ):
            response = method(url)
            self.assertEqual(response.status_code, 302)
            self.assertNotIn(self.secret, response.content.decode())

    def test_reading_pages_are_private_and_not_shared_cacheable(self):
        response = self.read()
        self.assertContains(response, self.secret)
        self.assertIn("no-store", response["Cache-Control"])
