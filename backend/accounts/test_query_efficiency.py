"""會員總覽統計只讀數字，不載入作品提示或其他會員的資料。"""
from django.core.cache import cache
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from books.models import Book, Chapter

from .models import User


class AccountSummaryQueryTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user("summary-owner", birth_date="1990-01-01")
        self.other = User.objects.create_user("summary-other", birth_date="1990-01-01")
        self.client.force_login(self.user)
        self.url = reverse("accounts:account")

    def make_books(self, user, start, count):
        for index in range(start, start + count):
            book = Book.objects.create(owner=user, title=f"統計作品 {index}", global_prompt="私人設定" * 1000)
            Chapter.objects.create(book=book, order=1, status=Chapter.Status.DONE, word_count=10 + index)
            Chapter.objects.create(book=book, order=2, status=Chapter.Status.DRAFT, word_count=100_000)

    def test_summary_queries_stay_constant_without_loading_book_text(self):
        self.make_books(self.user, 0, 2)
        self.make_books(self.other, 0, 3)
        self.client.get(self.url)
        counts = []
        for size in (2, 8):
            if size == 8:
                self.make_books(self.user, 2, 6)
            with CaptureQueriesContext(connection) as queries:
                response = self.client.get(self.url)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.context["book_count"], size)
            self.assertEqual(response.context["total_words"], sum(10 + index for index in range(size)))
            counts.append(len(queries))
            book_queries = [query["sql"] for query in queries if 'FROM "books_book"' in query["sql"]]
            self.assertEqual(len(book_queries), 1)
            self.assertTrue(all('"books_book"."global_prompt"' not in sql for sql in book_queries))
            self.assertTrue(all('"books_chapter"."content"' not in query["sql"] for query in queries))
        self.assertEqual(counts[0], counts[1])

    def test_empty_library_summary_returns_zero_even_when_another_member_has_books(self):
        self.make_books(self.other, 0, 2)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual((response.context["book_count"], response.context["total_words"]), (0, 0))
