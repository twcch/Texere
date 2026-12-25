"""輸入強化：奇形怪狀的 JSON 與 id 只會得到 4xx，不會讓伺服器 500。"""
from django.core.cache import cache
from django.test import RequestFactory, TestCase
from django.urls import reverse

from accounts.models import User
from books.models import Book, Chapter, Genre
from books.testing import publish_chapters

from .api import clean_id, json_body
from .models import SiteConfiguration


class JsonBodyTests(TestCase):
    def test_integer_over_the_python_digit_limit_is_treated_as_empty(self):
        body = '{"id":' + "1" * 5000 + "}"
        request = RequestFactory().post("/api/x/", data=body, content_type="application/json")
        self.assertEqual(json_body(request), {})

    def test_deeply_nested_json_is_treated_as_empty(self):
        body = "[" * 200_000 + "]" * 200_000
        request = RequestFactory().post("/api/x/", data=body, content_type="application/json")
        self.assertEqual(json_body(request), {})
        nested = '{"a":' * 200_000 + "1" + "}" * 200_000
        request = RequestFactory().post("/api/x/", data=nested, content_type="application/json")
        self.assertEqual(json_body(request), {})

    def test_nul_characters_are_dropped_but_escaped_backslashes_are_kept(self):
        """PostgreSQL 的文字與 JSON 欄位都不接受空字元；其餘內容（含寫成文字的反斜線 u0000）原樣保留。"""
        body = r'{"a": "x\u0000y", "b": ["\u0000\u0000", {"c": "\n\u0000\\\u0000"}], "d": "\\u0000", "\u0000k": 1}'
        request = RequestFactory().post("/api/x/", data=body, content_type="application/json")
        self.assertEqual(json_body(request), {"a": "xy", "b": ["", {"c": "\n\\"}], "d": "\\u0000", "k": 1})

    def test_clean_id_accepts_what_int_can_parse_and_rejects_the_rest(self):
        self.assertEqual(clean_id(" 42 "), 42)
        self.assertEqual(clean_id(42), 42)
        # 全形與其他十進位數字 int() 都認得；上標「²」isdigit 放行但 int() 會炸，這裡要擋
        self.assertEqual(clean_id("１２"), 12)
        self.assertEqual(clean_id("١٢"), 12)
        for raw in (True, None, 1.5, "1.5", "²", "-1x", "9" * 20, 2**63, [1], {"id": 1}):
            with self.subTest(raw=raw):
                self.assertIsNone(clean_id(raw))


class ApiInputHardeningTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user("hardening-member", birth_date="1990-01-01", credits=100)
        self.book = Book.objects.create(owner=self.user, title="強化測試")
        config = SiteConfiguration.get()
        config.chat_enabled = True
        config.save()
        self.client.force_login(self.user)

    def test_deeply_nested_json_does_not_crash_json_endpoints(self):
        body = "[" * 200_000 + "]" * 200_000
        response = self.client.patch(reverse("api:book", args=[self.book.pk]), data=body, content_type="application/json")
        self.assertLess(response.status_code, 500)
        response = self.client.post(reverse("api:conversations"), data=body, content_type="application/json")
        self.assertLess(response.status_code, 500)

    def test_oversized_json_integer_does_not_crash_or_change_a_book(self):
        body = '{"title":"不應寫入","id":' + "1" * 5000 + "}"
        response = self.client.patch(
            reverse("api:book", args=[self.book.pk]), data=body,
            content_type="application/json",
        )
        self.assertLess(response.status_code, 500)
        self.book.refresh_from_db()
        self.assertEqual(self.book.title, "強化測試")

    def test_nul_characters_do_not_crash_pages_forms_or_the_api(self):
        """網址裡的 %00、表單與 JSON 的空字元：去掉後照常處理，不讓資料庫的錯誤變成 500。"""
        chapter = publish_chapters(Chapter.objects.create(book=self.book, status=Chapter.Status.DONE, content="正文", word_count=2))
        Book.objects.filter(pk=self.book.pk).update(is_public=True)
        for query in ("q", "genre", "tag", "exclude_tag"):
            with self.subTest(shelf=query):
                self.assertEqual(self.client.get(reverse("books:shelf"), {query: "a\x00"}).status_code, 200)
        self.assertContains(self.client.get(reverse("books:my_books"), {"q": "強化\x00"}), "強化測試")
        response = self.client.post(reverse("books:my_books"), {"title": "空\x00字元", "genre": "", "blurb": "簡\x00介"})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(Book.objects.filter(owner=self.user, title="空字元", blurb="簡介").exists())
        response = self.client.patch(
            reverse("api:chapter", args=[self.book.pk, chapter.pk]),
            data=r'{"title": "章\u0000名", "content": "內\u0000文", "details": [{"label": "a\u0000", "value": "b\u0000"}]}',
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        chapter.refresh_from_db()
        self.assertEqual((chapter.title, chapter.content), ("章名", "內文"))

    def test_a_next_value_that_is_not_a_path_does_not_crash_the_redirect(self):
        """next 通過同站檢查但不含斜線時，redirect() 會把它當路由名稱反查而變成 500。"""
        publish_chapters(Chapter.objects.create(book=self.book, status=Chapter.Status.DONE, content="正文", word_count=2))
        Book.objects.filter(pk=self.book.pk).update(is_public=True)
        reader = User.objects.create_user("hardening-reader", birth_date="1990-01-01")
        self.client.force_login(reader)
        for url, data in (
            (reverse("books:bookmark", args=[self.book.pk]), {"bookmarked": "1"}),
            (reverse("books:author_follow", args=[self.user.pk]), {"following": "1"}),
            (reverse("accounts:complete_birth_date"), {}),
        ):
            for target in ("abc", "a\x00"):
                with self.subTest(url=url, next=target):
                    self.assertEqual(self.client.post(url, {**data, "next": target}).status_code, 302)

    def test_non_integer_model_and_oversized_book_ids_do_not_crash_chat(self):
        for body in ('{"model_id": "abc", "book_id": 1e400}', '{"model_id": [1], "book_id": "99999999999999999999999"}', '{"book_id": true}'):
            with self.subTest(body=body):
                response = self.client.post(reverse("api:conversations"), data=body, content_type="application/json")
                self.assertLess(response.status_code, 500)

    def test_superscripts_and_huge_numbers_in_genre_do_not_crash_book_creation(self):
        genre = Genre.objects.create(name="奇幻", sort_order=1)
        for raw in ("²", "9" * 30, "١٢٣٤٥٦", str(genre.pk)):
            with self.subTest(genre=raw):
                response = self.client.post(reverse("books:my_books"), {"title": "新作", "genre": raw, "blurb": ""})
                self.assertEqual(response.status_code, 302)
        created = Book.objects.filter(owner=self.user, title="新作").order_by("pk")
        self.assertEqual([book.genre_id for book in created], [None, None, None, genre.pk])
