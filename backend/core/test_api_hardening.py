"""輸入強化：奇形怪狀的 JSON 與 id 只會得到 4xx，不會讓伺服器 500。"""
from django.core.cache import cache
from django.test import RequestFactory, TestCase
from django.urls import reverse

from accounts.models import User
from books.models import Book, Genre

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
