"""分類年齡授權與可見書櫃排序不能造成局部寫入或洩漏隱藏作品。"""
from datetime import date
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from .models import Book, Genre


class AgeRestrictedBookSettingsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.author = get_user_model().objects.create_user(
            username="young-settings-author", birth_date=date(2007, 10, 1),
        )
        cls.adult = get_user_model().objects.create_user(
            username="adult-settings-author", birth_date=date(1993, 12, 18),
        )
        cls.genre = Genre.objects.create(name="一般設定分類")
        cls.restricted = Genre.objects.create(name="18禁")
        cls.book = Book.objects.create(
            owner=cls.author, title="原始書名", genre=cls.genre, global_prompt="原始提示", sort_order=8,
        )
        cls.detail = cls.book.prompt_details.create(label="世界", value="原始設定")
        cls.second = Book.objects.create(owner=cls.author, title="另一作品", sort_order=3)
        # 模擬既有作品後來由營運端改成限制分類。
        cls.hidden = Book.objects.create(
            owner=cls.author, title="不可見作品標題", genre=cls.restricted, sort_order=75,
        )

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        clock = patch("accounts.models.timezone.localdate", return_value=date(2026, 9, 30))
        clock.start()
        self.addCleanup(clock.stop)
        self.client.force_login(self.author)

    def reorder(self, ids):
        return self.client.put(
            reverse("api:book_order"), {"ids": ids}, content_type="application/json",
        )

    def test_denied_genre_change_does_not_write_any_fields_or_replace_prompt_details(self):
        updated_at = self.book.updated_at
        response = self.client.patch(
            reverse("api:book", args=[self.book.pk]),
            {
                "genre_id": self.restricted.pk,
                "title": "不應寫入",
                "global_prompt": "不應寫入",
                "is_public": True,
                "prompt_details": [{"label": "新世界", "value": "不應寫入"}],
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 403)
        self.book.refresh_from_db()
        self.assertEqual(self.book.title, "原始書名")
        self.assertEqual(self.book.global_prompt, "原始提示")
        self.assertEqual(self.book.genre_id, self.genre.pk)
        self.assertFalse(self.book.is_public)
        self.assertEqual(self.book.updated_at, updated_at)
        self.assertEqual(
            list(self.book.prompt_details.values_list("pk", "label", "value")),
            [(self.detail.pk, "世界", "原始設定")],
        )

    def test_adult_can_assign_restricted_genre_and_update_prompt_details(self):
        book = Book.objects.create(owner=self.adult, title="成年作品")
        self.client.force_login(self.adult)
        response = self.client.patch(
            reverse("api:book", args=[book.pk]),
            {"genre_id": self.restricted.pk, "prompt_details": [{"label": "世界", "value": "設定"}]},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        book.refresh_from_db()
        self.assertEqual(book.genre_id, self.restricted.pk)
        self.assertEqual(list(book.prompt_details.values_list("label", "value")), [("世界", "設定")])

    def test_visible_books_can_be_reordered_without_changing_hidden_books(self):
        original_times = dict(self.author.books.values_list("pk", "updated_at"))
        ids = [self.book.pk, self.second.pk]
        response = self.reorder(ids)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ids": ids})
        self.assertEqual(
            list(self.author.books.for_age(self.author).order_by("sort_order").values_list("pk", flat=True)),
            ids,
        )
        self.hidden.refresh_from_db()
        self.assertEqual(self.hidden.sort_order, 75)
        self.assertEqual(dict(self.author.books.values_list("pk", "updated_at")), original_times)

    def test_hidden_foreign_or_missing_ids_are_rejected_without_partial_reordering(self):
        foreign = Book.objects.create(owner=self.adult, title="其他作者作品")
        before = dict(self.author.books.values_list("pk", "sort_order"))
        for ids in (
            [self.second.pk, self.book.pk, self.hidden.pk],
            [self.second.pk, self.book.pk, foreign.pk],
            [self.book.pk],
        ):
            with self.subTest(ids=ids):
                response = self.reorder(ids)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json()["error"]["code"], "invalid_order")
                self.assertNotIn(self.hidden.title, response.content.decode())
                self.assertEqual(dict(self.author.books.values_list("pk", "sort_order")), before)

    def test_adult_ordering_still_requires_every_owned_book(self):
        get_user_model().objects.filter(pk=self.author.pk).update(birth_date=date(1993, 12, 18))
        missing = self.reorder([self.book.pk, self.second.pk])
        self.assertEqual(missing.status_code, 400)
        ids = [self.hidden.pk, self.book.pk, self.second.pk]
        response = self.reorder(ids)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ids": ids})
