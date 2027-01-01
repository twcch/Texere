"""會員閱讀日曆的同步、月曆和權限邊界。"""
from datetime import date
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import RequestFactory
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.lifecycle import account_export

from .models import Book, Chapter, Genre, ReadingActivity
from .reading_calendar import calendar_context
from .test_reader_library import ReaderLibraryTestCase
from .testing import publish_chapters


class ReadingCalendarTests(ReaderLibraryTestCase):
    def calendar(self, **kwargs):
        return self.client.get(reverse("books:reading_library"), {"tab": "calendar", **kwargs})

    def test_day_pagination_reuses_the_monthly_counts_and_skips_empty_month_totals(self):
        request = RequestFactory().get("/", {"month": "2024-02", "page": "2"})
        request.user = self.reader
        with self.assertNumQueries(1):
            empty = calendar_context(request)
            self.assertFalse(any(empty["stats"].values()))
            self.assertEqual(list(empty["page_obj"]), [])
        for order in range(4, 17):
            chapter = publish_chapters(Chapter.objects.create(
                book=self.book, order=order, title=f"章 {order}", status=Chapter.Status.DONE,
            ))
            ReadingActivity.objects.create(user=self.reader, day=date(2024, 2, 1), chapter=chapter)
        with self.assertNumQueries(3):
            page = calendar_context(request)["page_obj"]
            self.assertEqual(page.paginator.count, 13)
            self.assertEqual([row["chapter__published_title"] for row in page], ["章 16"])

    def test_only_successful_positive_updates_are_counted_and_clearing_is_scoped(self):
        self.assertEqual(self.put(ratio=0).status_code, 200)
        self.assertEqual(self.put(self.draft).status_code, 404)
        self.assertFalse(ReadingActivity.objects.exists())
        for ratio in (0.2, 0.5, 0.9):
            self.assertEqual(self.put(self.last, ratio=ratio).status_code, 200)
        conflict = self.client.put(
            reverse("api:reading_progress", args=[self.book.pk]),
            {"chapterId": self.first.pk, "ratio": 0.4}, content_type="application/json",
            headers={"X-Reading-Version": "empty"},
        )
        self.assertEqual(conflict.status_code, 409)
        row = ReadingActivity.objects.get()
        self.assertEqual((row.user_id, row.chapter_id, row.day), (self.reader.pk, self.last.pk, timezone.localdate()))
        ReadingActivity.objects.create(user=self.stranger, chapter=self.last, day=row.day)
        self.assertEqual(self.put(self.private_chapter, book=self.private).status_code, 200)
        self.assertEqual(self.progress("delete").status_code, 200)
        self.assertCountEqual(
            ReadingActivity.objects.values_list("user_id", "chapter_id"),
            [(self.reader.pk, self.private_chapter.pk), (self.stranger.pk, self.last.pk)],
        )

    def test_daily_chapters_use_published_order_and_month_totals_are_distinct(self):
        for n in (1, 3, 4, 5, 29):
            ReadingActivity.objects.create(user=self.reader, day=date(2024, 2, n), chapter=self.last)
        ReadingActivity.objects.create(user=self.reader, day=date(2024, 2, 29), chapter=self.first)
        ReadingActivity.objects.create(user=self.reader, day=date(2024, 3, 1), chapter=self.first)
        Chapter.objects.filter(pk=self.last.pk).update(title="尚未發布的新標題")
        with CaptureQueriesContext(connection) as queries:
            result = self.calendar(month="2024-02", day="4")
        self.assertEqual(result.context["stats"], {"days": 5, "streak": 3, "books": 1, "chapters": 2})
        self.assertEqual(result.context["selected_day"], date(2024, 2, 4))
        self.assertContains(result, reverse("books:reader_chapter", args=[self.book.pk, 2]) + "?return_to=")
        self.assertContains(result, self.last.published_title)
        self.assertNotContains(result, "尚未發布的新標題")
        self.assertIn("no-store", result["Cache-Control"])
        for query in queries:
            for field in ("content", "published_content", "prompt"):
                self.assertNotIn(f'"books_chapter"."{field}"', query["sql"])
        latest = self.calendar(month="2024-02", day="999")
        self.assertEqual(latest.context["selected_day"], date(2024, 2, 29))
        self.assertEqual(latest.context["page_obj"].paginator.count, 2)
        self.assertContains(latest, "month=2024-03")
        self.assertEqual(len(account_export(self.reader)["reading_calendar"]), 7)
        self.assertNotIn("尚未發布的新標題", str(account_export(self.reader)["reading_calendar"]))

    def test_inaccessible_chapters_are_excluded_from_all_totals_and_export(self):
        self.put()
        Chapter.objects.filter(pk=self.first.pk).update(title="作者修訂中的新標題")
        payload = account_export(self.reader)
        self.assertEqual(payload["reading_progress"][0]["chapter"], self.first.published_title)
        self.assertNotIn("作者修訂中的新標題", str(payload))
        ReadingActivity.objects.create(user=self.stranger, day=timezone.localdate(), chapter=self.last)
        self.assertEqual(self.calendar().context["stats"]["chapters"], 1)

        def hidden():
            result = self.calendar()
            self.assertNotContains(result, self.book.title)
            self.assertFalse(any(result.context["stats"].values()))
            exported = account_export(self.reader)
            self.assertEqual(exported["reading_calendar"], [])
            self.assertEqual(exported["reading_progress"][0]["chapter"], "")

        Book.objects.filter(pk=self.book.pk).update(is_public=False)
        hidden()
        Book.objects.filter(pk=self.book.pk).update(is_public=True, genre=Genre.objects.create(
            name="受限日曆", is_age_restricted=True,
        ))
        get_user_model().objects.filter(pk=self.reader.pk).update(birth_date="2012-01-01")
        self.reader.refresh_from_db()
        hidden()
        Book.objects.filter(pk=self.book.pk).update(genre=None)
        Chapter.objects.filter(pk=self.first.pk).update(published_at=None)
        hidden()
        self.client.logout()
        self.assertEqual(self.calendar().status_code, 302)

    def test_month_navigation_handles_boundaries_and_ignores_invalid_values(self):
        with patch("books.reading_calendar.timezone.localdate", return_value=date(2026, 1, 4)):
            for month in ("", "0000-00", "2026-13", "2099-01", "2025-02-01", "next"):
                result = self.calendar(month=month)
                self.assertEqual(result.context["month"], date(2026, 1, 1))
                self.assertContains(result, "month=2025-12")
                self.assertIsNone(result.context["next_month"])
