"""首頁接續與站內收件匣的來源權限、防洩漏及固定查詢量。"""
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import OperationalError, connection
from django.test import Client, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core.testing import lock_conflict
from core.texts import site_text

from .experience_models import InboxPreference, WorkspaceVisit
from .inbox import unread_count
from .journeys import resume_reading
from .models import Book, BookBookmark, BookUpdateSeen, Chapter, Genre
from .reader_models import ReadingProgress
from .testing import publish_chapters


class JourneyInboxTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.author = get_user_model().objects.create_user(username="journey-author", birth_date="1990-01-01")
        self.reader = get_user_model().objects.create_user(username="journey-reader", birth_date="1990-01-01")
        self.book = Book.objects.create(owner=self.author, title="可讀作品", is_public=True)
        self.first = publish_chapters(Chapter.objects.create(book=self.book, order=1, title="第一站", status="done", content="發布正文"))
        self.second = publish_chapters(Chapter.objects.create(book=self.book, order=3, title="第二站", status="done", content="第二站正文"))
        self.client.force_login(self.reader)

    def test_resume_reading_uses_current_published_order_and_rechecks_access(self):
        ReadingProgress.objects.create(user=self.reader, book=self.book, chapter=self.second, ratio=.4)
        self.assertEqual(resume_reading(self.reader)["url"], reverse("books:reader_chapter", args=[self.book.pk, 2]) + "?resume=1")
        response = self.client.get(reverse("books:home"))
        self.assertContains(response, "繼續閱讀")
        self.assertContains(response, "resume=1")
        # 作品改列限制級後，未滿 20 歲的會員不再取得續讀入口；解除後原位置仍在。
        Book.objects.filter(pk=self.book.pk).update(genre=Genre.objects.create(name="續讀改列限制", is_age_restricted=True))
        get_user_model().objects.filter(pk=self.reader.pk).update(birth_date="2012-01-01")
        self.reader.refresh_from_db()
        self.assertIsNone(resume_reading(self.reader))
        self.assertNotContains(self.client.get(reverse("books:home")), "resume=1")
        Book.objects.filter(pk=self.book.pk).update(genre=None)
        self.assertEqual(resume_reading(self.reader)["url"], reverse("books:reader_chapter", args=[self.book.pk, 2]) + "?resume=1")
        self.book.is_public = False
        self.book.save(update_fields=["is_public"])
        self.assertIsNone(resume_reading(self.reader))

    def test_workspace_visit_resumes_stable_chapter_and_tab_without_changing_manuscript(self):
        self.client.force_login(self.author)
        before = list(self.book.chapters.values("id", "content", "prompt", "updated_at"))
        url = reverse("api:workspace_visit", args=[self.book.pk])
        response = self.client.post(url, {"chapter_id": self.second.pk, "tab": "characters"}, content_type="application/json")
        self.assertEqual(response.status_code, 200)
        entry = reverse("books:studio", args=[self.book.pk])
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(entry)
        self.assertEqual(response["Location"], reverse("books:studio_chapter", args=[self.book.pk, self.second.pk]) + "?tab=characters")
        self.assertFalse(any('FROM "books_chapter"' in query["sql"] for query in queries))
        self.assertEqual(
            self.client.get(entry, {"tab": "settings"})["Location"],
            reverse("books:studio_chapter", args=[self.book.pk, self.second.pk]) + "?tab=settings",
        )
        self.assertEqual(list(self.book.chapters.values("id", "content", "prompt", "updated_at")), before)
        self.second.delete()
        response = self.client.get(entry)
        self.assertEqual(response["Location"], reverse("books:studio_chapter", args=[self.book.pk, self.first.pk]) + "?tab=characters")

    def test_redirect_preserves_tab_when_recreating_the_first_chapter(self):
        self.client.force_login(self.author)
        WorkspaceVisit.objects.create(book=self.book, chapter=self.first, tab="props")
        self.book.chapters.all().delete()
        entry = reverse("books:studio", args=[self.book.pk])
        response = self.client.get(entry, follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["active_tab"], "props")
        self.assertEqual(self.book.chapters.get().order, 1)

    def test_studio_recovers_expired_jobs_once_after_the_redirect(self):
        self.client.force_login(self.author)
        expired = timezone.now() - timedelta(minutes=12)
        self.book.chapters.update(status=Chapter.Status.GENERATING, updated_at=expired, generation_token="舊作業")
        Chapter.objects.filter(pk=self.first.pk).update(prior_status=Chapter.Status.DONE)
        with patch("books.studio_page.recover_stale_idea_batches") as recover:
            response = self.client.get(reverse("books:studio", args=[self.book.pk]), follow=True)
        self.assertEqual(response.status_code, 200)
        recover.assert_called_once_with(self.author)
        self.assertEqual(
            list(self.book.chapters.values_list("status", "generation_token")),
            [(Chapter.Status.DONE, ""), (Chapter.Status.DRAFT, "")],
        )

    def test_workspace_visit_rejects_other_owner_cross_book_tab_and_missing_csrf(self):
        url = reverse("api:workspace_visit", args=[self.book.pk])
        self.assertEqual(self.client.post(url, {"chapter_id": self.first.pk, "tab": "write"}, content_type="application/json").status_code, 404)
        self.client.force_login(self.author)
        other = Book.objects.create(owner=self.author, title="另一本")
        chapter = Chapter.objects.create(book=other, order=1)
        for data in [{"chapter_id": chapter.pk, "tab": "write"}, {"chapter_id": self.first.pk, "tab": "https://evil.example/"}, {"chapter_id": self.first.pk, "tab": {"write": True}}]:
            self.assertIn(self.client.post(url, data, content_type="application/json").status_code, [400, 404])
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.author)
        self.assertEqual(client.post(url, {}, content_type="application/json").status_code, 403)
        self.assertFalse(WorkspaceVisit.objects.exists())

    def bookmark_before_updates(self, user, book):
        mark = BookBookmark.objects.create(user=user, book=book)
        BookBookmark.objects.filter(pk=mark.pk).update(created_at=timezone.now() - timedelta(days=1))
        return mark

    def test_hub_lists_titles_without_chapter_bodies_and_open_advances_only_own_seen(self):
        other = get_user_model().objects.create_user(username="journey-other", birth_date="1990-01-01")
        self.bookmark_before_updates(self.reader, self.book)
        self.bookmark_before_updates(other, self.book)
        response = self.client.get(reverse("books:inbox"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual([(entry["kind"], entry["id"]) for entry in response.context["entries"]], [("updates", self.book.pk)])
        self.assertContains(response, self.book.title)
        for secret in ["發布正文", "第二站正文"]:
            self.assertNotContains(response, secret)
        self.assertEqual((unread_count(self.reader), unread_count(other), unread_count(self.author)), (1, 1, 0))
        open_url = reverse("books:inbox_open", args=["updates", self.book.pk])
        self.assertEqual(self.client.get(open_url).status_code, 405)
        self.assertEqual(self.client.post(open_url).status_code, 302)
        self.assertEqual((unread_count(self.reader), unread_count(other)), (0, 1))
        self.assertEqual(self.client.post(open_url).status_code, 302)
        self.assertEqual(list(BookUpdateSeen.objects.values_list("user_id", flat=True)), [self.reader.pk])
        self.client.force_login(self.author)
        self.assertEqual(self.client.post(open_url).status_code, 404)

    def test_private_book_and_age_remove_unread_and_direct_open(self):
        self.bookmark_before_updates(self.reader, self.book)
        open_url = reverse("books:inbox_open", args=["updates", self.book.pk])
        self.book.is_public = False
        self.book.save(update_fields=["is_public"])
        self.assertEqual(unread_count(self.reader), 0)
        self.assertEqual(self.client.post(open_url).status_code, 404)
        self.book.is_public = True
        self.book.genre = Genre.objects.create(name="年齡限制測試", is_age_restricted=True)
        self.book.save(update_fields=["is_public", "genre"])
        get_user_model().objects.filter(pk=self.reader.pk).update(birth_date="2012-01-01")
        self.reader.refresh_from_db()
        self.assertEqual(unread_count(self.reader), 0)
        self.assertEqual(self.client.post(open_url).status_code, 404)
        self.assertFalse(BookUpdateSeen.objects.exists())

    def test_preferences_mute_without_deleting_and_visible_counts_remain_fixed_queries(self):
        self.bookmark_before_updates(self.reader, self.book)
        unread_count(self.reader)
        with CaptureQueriesContext(connection) as small:
            before = unread_count(self.reader)
        for index in range(25):
            book = Book.objects.create(owner=self.author, title=f"更多更新{index}", is_public=True)
            publish_chapters(Chapter.objects.create(book=book, order=1, title="新章", status="done", content="PRIVATE_MORE"))
            self.bookmark_before_updates(self.reader, book)
        with CaptureQueriesContext(connection) as large:
            after = unread_count(self.reader)
        self.assertEqual(len(small), len(large))
        self.assertEqual(after, before + 25)
        # 已移除的「互動」來源欄位即使送來也只會被忽略。
        self.client.post(reverse("books:inbox_preferences"), {"replies": "on"})
        self.assertEqual(unread_count(self.reader), 0)
        self.assertFalse(InboxPreference.objects.get(user=self.reader).updates)
        self.assertEqual(BookBookmark.objects.filter(user=self.reader).count(), 26)
        self.client.post(reverse("books:inbox_preferences"), {"updates": "on"})
        self.assertEqual(unread_count(self.reader), after)

    def test_open_update_advances_only_update_seen_not_reading_progress(self):
        self.bookmark_before_updates(self.reader, self.book)
        self.assertTrue(any(item["kind"] == "updates" for item in self.client.get(reverse("books:inbox")).context["entries"]))
        response = self.client.post(reverse("books:inbox_open", args=["updates", self.book.pk]))
        self.assertIn(reverse("books:reader_chapter", args=[self.book.pk, 2]), response["Location"])
        self.assertContains(self.client.get(response["Location"]), "← 返回更新通知")
        self.assertFalse(ReadingProgress.objects.filter(user=self.reader).exists())
        self.assertFalse(any(item["kind"] == "updates" for item in self.client.get(reverse("books:inbox")).context["entries"]))

    def test_only_lock_conflicts_are_reported_as_busy_when_opening_an_update(self):
        """和標記已讀相同：鎖定衝突請會員稍後再試，連線中斷或磁碟已滿則照常往上拋，留下錯誤紀錄。"""
        BookBookmark.objects.create(user=self.reader, book=self.book)
        url = reverse("books:inbox_open", args=["updates", self.book.pk])
        with patch("books.inbox._advance_seen", side_effect=lock_conflict()):
            response = self.client.post(url, follow=True)
        self.assertRedirects(response, reverse("books:inbox"))
        self.assertContains(response, site_text("inbox.busy"))
        with patch("books.inbox._advance_seen", side_effect=OperationalError("could not extend file: No space left on device")):
            with self.assertRaises(OperationalError):
                self.client.post(url)

    def test_removed_community_comment_and_review_sources_are_rejected(self):
        for kind in ("community", "comments", "reviews", "review_replies"):
            with self.subTest(kind=kind):
                self.assertEqual(self.client.post(reverse("books:inbox_open", args=[kind, 1])).status_code, 404)
        self.bookmark_before_updates(self.reader, self.book)
        kinds = {item["kind"] for item in self.client.get(reverse("books:inbox")).context["entries"]}
        self.assertEqual(kinds, {"updates"})

    def test_hub_posts_require_csrf_and_summary_is_private(self):
        response = self.client.get(reverse("api:inbox_summary"))
        self.assertIn("no-store", response["Cache-Control"])
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.reader)
        self.assertEqual(csrf.post(reverse("books:inbox_open", args=["updates", self.book.pk])).status_code, 403)
        self.assertEqual(csrf.post(reverse("books:inbox_preferences"), {}).status_code, 403)
        self.assertEqual(csrf.post(reverse("books:inbox_seen"), {}).status_code, 403)

    def test_update_count_and_first_link_use_only_unseen_published_chapters(self):
        self.bookmark_before_updates(self.reader, self.book)
        Chapter.objects.create(book=self.book, order=2, title="章間私稿")
        Chapter.objects.filter(pk=self.second.pk).update(title="修改暫存")
        response = self.client.get(reverse("books:inbox"))
        self.assertEqual(response.context["entries"][0]["chapter_count"], 2)
        self.assertContains(response, self.second.published_title)
        self.assertNotContains(response, "修改暫存")
        self.assertNotContains(response, "章間私稿")
        opened = self.client.post(reverse("books:inbox_open", args=["updates", self.book.pk]), {"from": "first"})
        self.assertIn(reverse("books:reader_chapter", args=[self.book.pk, 1]), opened["Location"])
        self.assertEqual(unread_count(self.reader), 0)
        self.assertFalse(ReadingProgress.objects.exists())

    def test_bulk_seen_rechecks_access_and_does_not_swallow_new_arrivals(self):
        self.bookmark_before_updates(self.reader, self.book)
        url = reverse("books:inbox_seen")
        self.assertEqual(self.client.get(url).status_code, 405)
        snapshot = self.client.get(reverse("books:inbox")).context["entries"][0]["snapshot"]
        publish_chapters(Chapter.objects.create(book=self.book, order=4, title="追加", status="done", content="新正文"))
        self.client.post(url, {"item": [snapshot, "bad"]})
        self.assertFalse(BookUpdateSeen.objects.exists())
        newest = self.client.get(reverse("books:inbox")).context["entries"][0]["snapshot"]
        Book.objects.filter(pk=self.book.pk).update(is_public=False)
        self.client.post(url, {"item": [newest]})
        self.assertFalse(BookUpdateSeen.objects.exists())
        Book.objects.filter(pk=self.book.pk).update(is_public=True)
        self.client.post(url, {"item": [newest]})
        self.assertEqual(unread_count(self.reader), 0)
        self.assertFalse(ReadingProgress.objects.exists())

    def test_bulk_seen_is_scoped_to_displayed_page(self):
        for n in range(21):
            book = Book.objects.create(owner=self.author, title=f"分頁更新{n}", is_public=True)
            publish_chapters(Chapter.objects.create(book=book, order=1, title="新章", status="done", content="新正文"))
            self.bookmark_before_updates(self.reader, book)
        inbox = reverse("books:inbox")
        first_page = self.client.get(inbox)
        second_page = self.client.get(inbox, {"page": 2})
        self.assertEqual(len(first_page.context["entries"]), 20)
        self.assertEqual(len(second_page.context["entries"]), 1)
        self.assertContains(first_page, "?page=2")
        self.client.post(reverse("books:inbox_seen"), {"item": [row["snapshot"] for row in first_page.context["entries"]]})
        self.assertEqual(unread_count(self.reader), 1)
        self.assertEqual(self.client.get(inbox).context["entries"], second_page.context["entries"])
