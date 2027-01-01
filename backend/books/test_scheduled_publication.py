"""排程發布：作者排定時間，到期由排程指令以同一套 CAS 發布；草稿變更、生成中或空稿就不發布。"""
import json
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from books.chapter_publication import draft_publication_token, publish_due_chapters
from books.models import Book, Chapter


class ScheduledPublicationTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.author = get_user_model().objects.create_user(username="schedule-author", birth_date="1990-01-01")
        self.reader = get_user_model().objects.create_user(username="schedule-reader", birth_date="1990-01-01")
        self.book = Book.objects.create(owner=self.author, title="排程作品", is_public=True)
        self.chapter = Chapter.objects.create(
            book=self.book, title="排程章", content="排程發布的正文。", word_count=8, status=Chapter.Status.DONE,
        )
        self.url = reverse("api:chapter_publication", args=[self.book.pk, self.chapter.pk])
        self.client.force_login(self.author)

    def post(self, **payload):
        return self.client.post(self.url, json.dumps(payload), content_type="application/json")

    def schedule(self, when=None):
        when = when or timezone.now() + timedelta(hours=2)
        return self.post(action="schedule", expected_token=draft_publication_token(self.chapter), publish_at=when.isoformat()), when

    def test_schedule_publishes_only_when_due_and_readers_see_the_scheduled_draft(self):
        response, when = self.schedule()
        self.assertEqual(response.status_code, 200, response.content)
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.scheduled_publish_at, when.replace(microsecond=when.microsecond))
        self.assertEqual(self.chapter.scheduled_token, draft_publication_token(self.chapter))
        preview = self.client.get(self.url).json()
        self.assertEqual(preview["chapter"]["scheduled_publish_at"], self.chapter.scheduled_publish_at.isoformat())
        self.assertEqual(preview["chapter"]["schedule_note"], "")
        self.assertEqual(publish_due_chapters(now=when - timedelta(minutes=1)), {"published": 0, "skipped": 0})
        self.chapter.refresh_from_db()
        self.assertIsNone(self.chapter.published_at)
        self.assertEqual(publish_due_chapters(now=when + timedelta(seconds=1)), {"published": 1, "skipped": 0})
        self.chapter.refresh_from_db()
        self.assertIsNotNone(self.chapter.published_at)
        self.assertEqual(self.chapter.published_content, "排程發布的正文。")
        self.assertIsNone(self.chapter.scheduled_publish_at)
        self.assertEqual(self.chapter.scheduled_token, "")
        self.client.force_login(self.reader)
        page = self.client.get(reverse("books:reader", args=[self.book.pk]))
        self.assertContains(page, "排程發布的正文。")

    def test_edited_draft_is_not_published_and_the_author_sees_why(self):
        _, when = self.schedule()
        Chapter.objects.filter(pk=self.chapter.pk).update(content="排程後又改過的草稿")
        self.assertEqual(publish_due_chapters(now=when + timedelta(minutes=1)), {"published": 0, "skipped": 1})
        self.chapter.refresh_from_db()
        self.assertIsNone(self.chapter.published_at)
        self.assertIsNone(self.chapter.scheduled_publish_at)
        self.assertEqual(self.chapter.schedule_note, "conflict")
        self.assertEqual(self.client.get(self.url).json()["chapter"]["schedule_note"], "conflict")
        # 重新預覽排程後提示清除
        response, _ = self.schedule()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.get(self.url).json()["chapter"]["schedule_note"], "")

    def test_generating_chapter_is_skipped_at_due_time(self):
        _, when = self.schedule()
        Chapter.objects.filter(pk=self.chapter.pk).update(status=Chapter.Status.GENERATING)
        self.assertEqual(publish_due_chapters(now=when + timedelta(minutes=1)), {"published": 0, "skipped": 1})
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.schedule_note, "busy")
        self.assertIsNone(self.chapter.published_at)

    def test_invalid_times_stale_tokens_and_strangers_are_refused(self):
        past, _ = self.schedule(timezone.now() - timedelta(minutes=5))
        self.assertEqual(past.status_code, 400)
        far, _ = self.schedule(timezone.now() + timedelta(days=400))
        self.assertEqual(far.status_code, 400)
        stale = self.post(action="schedule", expected_token="0" * 64, publish_at=(timezone.now() + timedelta(hours=1)).isoformat())
        self.assertEqual(stale.status_code, 409)
        garbage = self.post(action="schedule", expected_token=draft_publication_token(self.chapter), publish_at="明天")
        self.assertEqual(garbage.status_code, 400)
        self.chapter.refresh_from_db()
        self.assertIsNone(self.chapter.scheduled_publish_at)
        self.client.force_login(self.reader)
        self.assertEqual(self.post(action="schedule", expected_token="x", publish_at="2030-01-01T00:00:00+08:00").status_code, 404)

    def test_cancel_clears_the_schedule_and_needs_an_existing_one(self):
        self.assertEqual(self.post(action="cancel_schedule").status_code, 409)
        self.schedule()
        response = self.post(action="cancel_schedule")
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()["scheduled_publish_at"])
        self.chapter.refresh_from_db()
        self.assertIsNone(self.chapter.scheduled_publish_at)
        self.assertEqual(self.chapter.scheduled_token, "")

    def test_immediate_publish_clears_a_pending_schedule(self):
        self.schedule()
        response = self.post(expected_token=draft_publication_token(self.chapter))
        self.assertEqual(response.status_code, 200)
        self.chapter.refresh_from_db()
        self.assertIsNotNone(self.chapter.published_at)
        self.assertIsNone(self.chapter.scheduled_publish_at)

    def test_republishing_an_unchanged_chapter_answers_with_the_cleared_schedule(self):
        """已發布、沒再改過的章節帶著排程時按立即發布：排程清掉了，回應不能還帶著舊的排程時間。"""
        token = draft_publication_token(self.chapter)
        self.assertEqual(self.post(expected_token=token).status_code, 200)
        scheduled, _ = self.schedule()
        self.assertEqual(scheduled.status_code, 200, scheduled.content)

        response = self.post(expected_token=token)

        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json()["unchanged"])
        self.chapter.refresh_from_db()
        self.assertIsNone(self.chapter.scheduled_publish_at)
        self.assertIsNone(response.json()["scheduled_publish_at"])

    def test_command_publishes_due_chapters_and_dry_run_only_lists(self):
        _, when = self.schedule()
        output = StringIO()
        with patch("books.management.commands.publish_scheduled_chapters.timezone.now", return_value=when + timedelta(minutes=1)):
            call_command("publish_scheduled_chapters", dry_run=True, stdout=output)
            self.chapter.refresh_from_db()
            self.assertIsNone(self.chapter.published_at)
            self.assertIn("排程章", output.getvalue())
            call_command("publish_scheduled_chapters", stdout=output)
        self.chapter.refresh_from_db()
        self.assertIsNotNone(self.chapter.published_at)
