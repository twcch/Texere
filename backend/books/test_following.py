"""作者追蹤與完成章節更新的權限、查閱競態及固定查詢量。"""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from html.parser import HTMLParser
from threading import Barrier, Event, current_thread
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.conf import settings
from django.contrib.messages.storage.cookie import CookieStorage
from django.core.cache import cache
from django.db import (
    IntegrityError,
    OperationalError,
    close_old_connections,
    connection,
    transaction,
)
from django.http import Http404
from django.test import Client, RequestFactory, TestCase, TransactionTestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from books.testing import publish_chapters
from core.testing import lock_conflict

from .follow_models import AuthorFollow, BookUpdateSeen
from .following import _advance_seen, _pagination, _update_books, mark_update_seen
from .models import Book, Chapter, Genre
from .reader_models import BookBookmark


class FollowingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.author = User.objects.create_user(username="follow-author", pen_name="追更作者", birth_date="1990-01-01", email="AUTHOR_PRIVATE_EMAIL@example.com")
        cls.reader = User.objects.create_user(username="follow-reader", birth_date="1990-01-01")
        cls.other = User.objects.create_user(username="follow-other", birth_date="1990-01-01")
        cls.minor = User.objects.create_user(username="follow-minor", birth_date=timezone.localdate() - timedelta(days=365 * 10))
        cls.t0 = timezone.now() - timedelta(days=10)
        cls.t1 = cls.t0 + timedelta(days=1)
        cls.t2 = cls.t0 + timedelta(days=2)
        cls.book = Book.objects.create(owner=cls.author, title="追更港灣故事", blurb="公開故事簡介", is_public=True, global_prompt="PRIVATE_GLOBAL_PROMPT")
        cls.first = publish_chapters(Chapter.objects.create(book=cls.book, order=2, title="較早的完成章", status=Chapter.Status.DONE, content="FIRST_BODY_SECRET", word_count=50))
        cls.latest = publish_chapters(Chapter.objects.create(book=cls.book, order=7, title="更新的完成章", status=Chapter.Status.DONE, content="LATEST_BODY_SECRET", prompt="PRIVATE_CHAPTER_PROMPT", word_count=70))
        cls.draft = Chapter.objects.create(book=cls.book, order=3, title="DRAFT_TITLE_SECRET", content="DRAFT_BODY_SECRET")
        Chapter.objects.filter(pk=cls.first.pk).update(updated_at=cls.t0, published_at=cls.t0)
        Chapter.objects.filter(pk=cls.latest.pk).update(updated_at=cls.t1, published_at=cls.t1)
        cls.private = Book.objects.create(owner=cls.author, title="PRIVATE_BOOK_SECRET")
        publish_chapters(Chapter.objects.create(book=cls.private, title="PRIVATE_TITLE_SECRET", status=Chapter.Status.DONE))
        cls.empty = Book.objects.create(owner=cls.other, title="EMPTY_BOOK_SECRET", is_public=True)
        cls.restricted = Genre.objects.create(name="追更限制級", is_age_restricted=True)
        cls.adult_book = Book.objects.create(owner=cls.author, genre=cls.restricted, title="AGE_RESTRICTED_TITLE", is_public=True)
        cls.adult_chapter = publish_chapters(Chapter.objects.create(book=cls.adult_book, title="AGE_RESTRICTED_CHAPTER", status=Chapter.Status.DONE, content="AGE_BODY_SECRET"))
        cls.inactive = User.objects.create_user(username="follow-inactive", birth_date="1990-01-01", is_active=False)
        cls.inactive_book = Book.objects.create(owner=cls.inactive, title="INACTIVE_BOOK_SECRET", is_public=True)
        publish_chapters(Chapter.objects.create(book=cls.inactive_book, status=Chapter.Status.DONE))

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.client.force_login(self.reader)

    def follow(self, user=None, author=None, at=None):
        row = AuthorFollow.objects.create(user=user or self.reader, author=author or self.author)
        AuthorFollow.objects.filter(pk=row.pk).update(created_at=at or self.t0)
        return row

    def bookmark(self, book=None, user=None, at=None):
        row = BookBookmark.objects.create(user=user or self.reader, book=book or self.book)
        BookBookmark.objects.filter(pk=row.pk).update(created_at=at or self.t0)
        return row

    def updates(self, tab=None):
        return self.client.get(reverse("books:book_updates"), {"tab": tab} if tab else {})

    def mark(self, book=None, **data):
        return self.client.post(reverse("books:mark_update_seen", args=[(book or self.book).pk]), data)

    def test_tracking_joins_are_scoped_to_one_reader_and_reused_for_the_threshold(self):
        self.follow(at=self.t0)
        self.bookmark(at=self.t2)
        self.follow(user=self.other, at=self.t2)
        self.bookmark(user=self.other, at=self.t2)
        BookUpdateSeen.objects.create(user=self.other, book=self.book, checked_at=self.t2)
        unread = _update_books(self.reader).filter(pk=self.book.pk, has_unseen_update=True)
        with CaptureQueriesContext(connection) as queries:
            book = unread.get()
        self.assertEqual(book.update_threshold, self.t0)
        self.assertIsNone(book.checked_at)
        self.assertFalse(_update_books(self.other).get(pk=self.book.pk).has_unseen_update)
        # 收藏和追蹤各用於候選書及時間聯結，已讀紀錄只需聯結一次。
        sql = queries[0]["sql"]
        for model, limit in ((BookBookmark, 2), (AuthorFollow, 2), (BookUpdateSeen, 1)):
            self.assertLessEqual(sql.count(f'"{model._meta.db_table}"'), limit)

    def test_anonymous_author_page_only_has_visible_public_works_and_signature(self):
        self.client.logout()
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(reverse("books:author_detail", args=[self.author.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.author.pen_name)
        self.assertContains(response, self.book.title)
        for secret in [self.author.email, "1990-01-01", self.private.title, self.adult_book.title, self.inactive_book.title, self.first.content, self.latest.content, self.draft.title, self.book.global_prompt]:
            self.assertNotContains(response, secret)
        profile = response.context["profile_author"]
        self.assertFalse(hasattr(profile, "email"))
        self.assertFalse(hasattr(profile, "birth_date"))
        for book in response.context["author_books"]:
            self.assertIn("global_prompt", book.get_deferred_fields())
            self.assertIn("email", book.owner.get_deferred_fields())
        self.assertFalse(any('"books_chapter"."content"' in query["sql"] for query in queries))
        login_url = reverse("accounts:login") + "?next="
        self.assertContains(response, login_url)
        self.assertEqual(AuthorFollow.objects.count(), 0)
        self.assertEqual(BookUpdateSeen.objects.count(), 0)

    def test_author_visibility_rechecks_age_inactive_and_completed_work(self):
        for author in [self.inactive, self.other]:
            self.assertEqual(self.client.get(reverse("books:author_detail", args=[author.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("books:author_detail", args=[999999])).status_code, 404)
        response = self.client.get(reverse("books:author_detail", args=[self.author.pk]))
        self.assertContains(response, self.adult_book.title)
        self.client.force_login(self.minor)
        self.assertNotContains(self.client.get(reverse("books:author_detail", args=[self.author.pk])), self.adult_book.title)
        Book.objects.filter(pk=self.book.pk).update(is_public=False)
        self.assertEqual(self.client.get(reverse("books:author_detail", args=[self.author.pk])).status_code, 404)
        self.client.force_login(self.reader)
        self.assertEqual(self.client.get(reverse("books:author_detail", args=[self.author.pk])).status_code, 200)

    def test_follow_posts_are_idempotent_validate_state_and_keep_creation_time(self):
        url = reverse("books:author_follow", args=[self.author.pk])
        self.assertEqual(self.client.get(url).status_code, 405)
        self.assertEqual(self.client.post(url, {"following": "wrong"}).status_code, 400)
        self.assertEqual(self.client.post(url, {"following": "1"}).status_code, 302)
        first_at = AuthorFollow.objects.get(user=self.reader, author=self.author).created_at
        self.client.post(url, {"following": "1"})
        self.assertEqual(AuthorFollow.objects.get(user=self.reader, author=self.author).created_at, first_at)
        response = self.client.post(url, {"following": "0", "next": "https://outside.invalid/"})
        self.assertRedirects(response, reverse("books:author_detail", args=[self.author.pk]), fetch_redirect_response=False)
        self.assertFalse(AuthorFollow.objects.filter(user=self.reader, author=self.author).exists())
        self.client.force_login(self.author)
        self.assertEqual(self.client.post(url, {"following": "1"}).status_code, 400)

    def test_database_blocks_duplicate_and_self_follow(self):
        self.follow()
        with self.assertRaises(IntegrityError), transaction.atomic():
            AuthorFollow.objects.create(user=self.reader, author=self.author)
        with self.assertRaises(IntegrityError), transaction.atomic():
            AuthorFollow.objects.create(user=self.reader, author=self.reader)

    def test_follow_and_mark_seen_require_csrf(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.reader)
        self.assertEqual(client.post(reverse("books:author_follow", args=[self.author.pk]), {"following": "1"}).status_code, 403)
        self.follow()
        self.assertEqual(client.post(reverse("books:mark_update_seen", args=[self.book.pk])).status_code, 403)
        page = client.get(reverse("books:book_updates"))
        token = page.cookies[settings.CSRF_COOKIE_NAME].value
        self.assertEqual(client.post(reverse("books:mark_update_seen", args=[self.book.pk]), {"csrfmiddlewaretoken": token}).status_code, 302)

    def test_member_pages_return_to_original_url_after_login(self):
        self.client.logout()
        for name in ["following_authors", "book_updates"]:
            url = reverse("books:" + name)
            response = self.client.get(url + "?page=2")
            self.assertEqual(response.status_code, 302)
            self.assertEqual(parse_qs(urlsplit(response.url).query)["next"], [url + "?page=2"])

    def test_follow_feed_has_no_body_and_uses_current_done_chapter_number(self):
        self.follow()
        response = self.updates()
        self.assertContains(response, self.latest.title)
        self.assertContains(response, "已完成章節更新（含修訂）")
        self.assertContains(response, reverse("books:reader_chapter", args=[self.book.pk, 2]))
        for secret in [self.first.content, self.latest.content, self.latest.prompt, self.draft.title, self.private.title, self.book.global_prompt]:
            self.assertNotContains(response, secret)
        self.assertEqual(BookUpdateSeen.objects.count(), 0)
        self.assertEqual(AuthorFollow.objects.count(), 1)
        self.assertEqual([book.pk for book in response.context["update_books"] if book.pk == self.book.pk], [self.book.pk])

    def test_bookmarks_feed_without_follow_and_never_uses_other_members_sources(self):
        self.bookmark()
        self.follow(user=self.other)
        response = self.updates()
        self.assertContains(response, self.book.title)
        self.assertNotContains(response, self.adult_book.title)
        self.assertEqual(len(response.context["update_books"]), 1)
        self.client.force_login(self.minor)
        self.assertEqual(len(self.updates("all").context["update_books"]), 0)

    def test_existing_chapters_before_tracking_do_not_become_new_updates(self):
        self.follow(at=self.t2)
        self.assertNotContains(self.updates(), self.book.title)
        self.assertContains(self.updates("all"), self.book.title)
        Chapter.objects.filter(pk=self.latest.pk).update(updated_at=self.t2 + timedelta(hours=1), published_at=self.t2 + timedelta(hours=1))
        self.assertContains(self.updates(), self.book.title)

    def test_later_bookmark_does_not_hide_update_since_earlier_author_follow(self):
        self.follow(at=self.t0)
        self.bookmark(at=self.t2)
        self.assertContains(self.updates(), self.book.title)
        self.assertEqual(_update_books(self.reader).get(pk=self.book.pk).tracking_started_at, self.t0)

    def test_old_seen_time_does_not_revive_updates_when_tracking_starts_again(self):
        self.bookmark(at=self.t2)
        BookUpdateSeen.objects.create(user=self.reader, book=self.book, checked_at=self.t0)
        book = _update_books(self.reader).get(pk=self.book.pk)
        self.assertEqual(book.tracking_started_at, self.t2)
        self.assertEqual(book.update_threshold, self.t2)
        self.assertFalse(book.has_unseen_update)

    def test_book_settings_and_draft_updates_do_not_create_completed_chapter_notice(self):
        self.follow(at=self.t2)
        Book.objects.filter(pk=self.book.pk).update(updated_at=self.t2 + timedelta(days=3), blurb="只改作品設定")
        Chapter.objects.filter(pk=self.draft.pk).update(updated_at=self.t2 + timedelta(days=4))
        self.assertNotContains(self.updates(), self.book.title)
        Chapter.objects.filter(pk=self.latest.pk).update(updated_at=self.t2 + timedelta(days=1), published_at=self.t2 + timedelta(days=1))
        self.assertContains(self.updates(), self.book.title)

    def test_mark_uses_server_snapshot_reappears_after_revision_and_never_overwrites_progress(self):
        self.bookmark()
        response = self.mark(checked_at="2999-12-31T00:00:00Z")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(BookUpdateSeen.objects.get(user=self.reader, book=self.book).checked_at, self.t1)
        self.assertNotContains(self.updates(), self.book.title)
        Chapter.objects.filter(pk=self.latest.pk).update(updated_at=self.t2, published_at=self.t2)
        self.assertContains(self.updates(), self.book.title)
        self.assertNotIn("chapter", {field.name for field in BookUpdateSeen._meta.fields})

    def test_delayed_older_mark_does_not_regress_newer_seen_time(self):
        self.bookmark()
        _advance_seen(self.reader, self.book.pk, self.t2)
        _advance_seen(self.reader, self.book.pk, self.t1)
        self.assertEqual(BookUpdateSeen.objects.get(user=self.reader, book=self.book).checked_at, self.t2)
        self.assertEqual(BookUpdateSeen.objects.filter(user=self.reader, book=self.book).count(), 1)
        with self.assertRaises(IntegrityError), transaction.atomic():
            BookUpdateSeen.objects.create(user=self.reader, book=self.book, checked_at=self.t1)

    def test_mark_rechecks_subscription_public_age_done_and_active_author(self):
        self.assertEqual(self.mark().status_code, 404)
        self.follow()
        self.assertEqual(self.client.get(reverse("books:mark_update_seen", args=[self.book.pk])).status_code, 405)
        self.assertEqual(self.mark(self.private).status_code, 404)
        self.client.force_login(self.minor)
        self.follow(user=self.minor)
        self.assertNotContains(self.updates("all"), self.adult_book.title)
        self.assertEqual(self.mark(self.adult_book).status_code, 404)
        self.client.force_login(self.reader)
        Book.objects.filter(pk=self.book.pk).update(is_public=False)
        self.assertEqual(self.mark().status_code, 404)
        Book.objects.filter(pk=self.book.pk).update(is_public=True)
        Chapter.objects.filter(book=self.book).update(status=Chapter.Status.DRAFT, published_at=None)
        self.assertEqual(self.mark().status_code, 404)
        Chapter.objects.filter(pk=self.latest.pk).update(status=Chapter.Status.DONE)
        User.objects.filter(pk=self.author.pk).update(is_active=False)
        self.assertEqual(self.mark().status_code, 404)
        self.assertNotContains(self.updates("all"), self.book.title)
        self.assertEqual(BookUpdateSeen.objects.count(), 0)

    def test_empty_states_and_following_author_page_only_exposes_public_author_details(self):
        self.assertContains(self.client.get(reverse("books:following_authors")), "還沒有追蹤的作者")
        self.assertContains(self.updates(), "目前沒有尚未查閱的更新")
        self.assertContains(self.updates("all"), "還沒有可顯示的追蹤作品")
        self.follow()
        response = self.client.get(reverse("books:following_authors"))
        self.assertContains(response, self.author.author_name)
        self.assertNotContains(response, self.author.email)
        self.assertEqual(len(response.context["author_cards"]), 1)

    def _query_count(self, url):
        self.client.get(url)
        with CaptureQueriesContext(connection) as captured:
            response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        return len(captured)

    def test_author_and_update_query_counts_stay_fixed_as_book_count_grows(self):
        self.follow()
        author_url = reverse("books:author_detail", args=[self.author.pk])
        update_url = reverse("books:book_updates")
        small = (self._query_count(author_url), self._query_count(update_url))
        for index in range(8):
            book = Book.objects.create(owner=self.author, title=f"固定查詢作品 {index}", is_public=True)
            publish_chapters(Chapter.objects.create(book=book, title=f"完成章 {index}", status=Chapter.Status.DONE))
        self.assertEqual(small, (self._query_count(author_url), self._query_count(update_url)))
        response = self.updates()
        updates = list(response.context["update_books"])
        self.assertEqual(len(updates), 10)
        self.assertEqual(updates[-1].pk, self.book.pk)
        self.assertEqual(response.context["page_obj"].paginator.per_page, 20)

    def test_following_query_count_stays_fixed_and_has_twelve_author_pages(self):
        self.follow()
        url = reverse("books:following_authors")
        small = self._query_count(url)
        for index in range(12):
            author = User.objects.create_user(username=f"follow-many-{index}", birth_date="1990-01-01")
            book = Book.objects.create(owner=author, title=f"作者公開作 {index}", is_public=True)
            publish_chapters(Chapter.objects.create(book=book, status=Chapter.Status.DONE))
            self.follow(author=author)
        self.assertEqual(small, self._query_count(url))
        response = self.client.get(url)
        self.assertEqual(len(response.context["author_cards"]), 12)
        self.assertEqual(response.context["page_obj"].paginator.count, 13)
        last = self.client.get(url + "?page=2")
        self.assertEqual(last.context["author_cards"][0]["author"].pk, self.author.pk)

    def test_all_updates_reading_links_preserve_tab_and_page_return_path(self):
        self.follow()
        response = self.client.get(reverse("books:book_updates"), {"tab": "all", "page": "2"})
        destination = response.request["PATH_INFO"] + "?tab=all&page=2"

        class ReadingLinks(HTMLParser):
            def __init__(self):
                super().__init__()
                self.links = []

            def handle_starttag(self, tag, attrs):
                href = dict(attrs).get("href", "")
                if tag == "a" and "/chapters/" in urlsplit(href).path:
                    self.links.append(href)

        parser = ReadingLinks()
        parser.feed(response.content.decode())
        # 書名、完成章名及閱讀按鈕，三個入口都保留同一清單來源。
        self.assertEqual(len(parser.links), 6)
        for href in parser.links:
            self.assertEqual(parse_qs(urlsplit(href).query)["return_to"], [destination])
        reader = self.client.get(parser.links[0])
        self.assertEqual(reader.context["reader_return_url"], destination)

    def test_deleted_latest_chapter_between_queries_does_not_show_stale_card(self):
        self.bookmark()

        def paginate_then_remove_latest(*args, **kwargs):
            context = _pagination(*args, **kwargs)
            Chapter.objects.filter(pk=self.latest.pk).delete()
            return context

        with patch("books.following._pagination", side_effect=paginate_then_remove_latest):
            response = self.updates("all")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["update_books"], [])
        self.assertNotContains(response, self.latest.title)
        self.assertNotContains(response, self.book.title)


class FollowingTransactionTests(TransactionTestCase):
    """以兩條真實連線驗證同會員請求依序處理、鎖定衝突後重試，以及每次重試的授權快照。"""

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.author = User.objects.create_user(username="transaction-follow-author", birth_date="1990-01-01")
        self.reader = User.objects.create_user(username="transaction-follow-reader", birth_date="1990-01-01")
        self.book = Book.objects.create(owner=self.author, title="交易查閱作品", is_public=True)
        self.chapter = publish_chapters(Chapter.objects.create(book=self.book, title="交易完成章", status=Chapter.Status.DONE))
        AuthorFollow.objects.create(user=self.reader, author=self.author)
        self.request_factory = RequestFactory()

    def request(self):
        request = self.request_factory.post(reverse("books:mark_update_seen", args=[self.book.pk]))
        request.user = self.reader
        request._messages = CookieStorage(request)
        return request

    def test_concurrent_initial_seen_writes_preserve_single_record(self):
        barrier = Barrier(2)

        def worker(_index):
            close_old_connections()
            try:
                # 同步在交易入口，不能在已取得寫入權後等待另一個 writer。
                barrier.wait(timeout=5)
                return mark_update_seen(self.request(), self.book.pk).status_code
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = list(pool.map(worker, [1, 2]))
        self.assertEqual(statuses, [302, 302])
        seen = BookUpdateSeen.objects.get(user=self.reader, book=self.book)
        self.assertEqual(seen.checked_at, self.chapter.updated_at)
        _advance_seen(self.reader, self.book.pk, self.chapter.updated_at - timedelta(days=1))
        seen.refresh_from_db()
        self.assertEqual(seen.checked_at, self.chapter.updated_at)

    def test_lock_timeout_is_retried_in_a_new_transaction_after_the_writer_commits(self):
        writer_holds_lock = Event()
        contender_retried = Event()
        writer_committed = Event()
        writer_name = None

        def hold_writer(user, book_id, checked_at):
            if current_thread().name == writer_name:
                writer_holds_lock.set()
                self.assertTrue(contender_retried.wait(timeout=5))
            return _advance_seen(user, book_id, checked_at)

        def wait_for_commit(_duration):
            self.assertFalse(connection.in_atomic_block)
            contender_retried.set()
            self.assertTrue(writer_committed.wait(timeout=5))

        def writer():
            nonlocal writer_name
            close_old_connections()
            try:
                writer_name = current_thread().name
                response = mark_update_seen(self.request(), self.book.pk)
                writer_committed.set()
                return response.status_code
            finally:
                connection.close()

        def contender():
            close_old_connections()
            try:
                self.assertTrue(writer_holds_lock.wait(timeout=5))
                # 只縮短這條連線的等候時間，由應用層在新交易重試。
                with connection.cursor() as cursor:
                    cursor.execute("PRAGMA busy_timeout = 50")
                return mark_update_seen(self.request(), self.book.pk).status_code
            finally:
                connection.close()

        with patch("books.following._advance_seen", side_effect=hold_writer) as advance:
            with patch("books.following.sleep", side_effect=wait_for_commit) as pause:
                with ThreadPoolExecutor(max_workers=2) as pool:
                    first = pool.submit(writer)
                    second = pool.submit(contender)
                    statuses = [first.result(timeout=10), second.result(timeout=10)]
        self.assertEqual(statuses, [302, 302])
        pause.assert_called_once()
        self.assertEqual(advance.call_count, 2)
        self.assertEqual(BookUpdateSeen.objects.filter(user=self.reader, book=self.book).count(), 1)
        self.assertEqual(BookUpdateSeen.objects.get(user=self.reader, book=self.book).checked_at, self.chapter.updated_at)

    def test_seen_transaction_takes_write_lock_before_reading_authorization(self):
        last_login = self.reader.last_login
        with CaptureQueriesContext(connection) as queries:
            response = mark_update_seen(self.request(), self.book.pk)
        self.assertEqual(response.status_code, 302)
        actions = [query["sql"] for query in queries]
        self.assertEqual(actions[0], "BEGIN IMMEDIATE")
        self.assertIn('FROM "accounts_user"', actions[1])
        self.assertIn('"is_active"', actions[1])
        self.assertFalse(any(sql.startswith('UPDATE "accounts_user"') for sql in actions))
        self.reader.refresh_from_db()
        self.assertEqual(self.reader.last_login, last_login)

    def test_retry_rechecks_member_status_after_another_writer_deactivates_the_reader(self):
        def deactivate(_duration):
            User.objects.filter(pk=self.reader.pk).update(is_active=False)

        with patch("books.following._advance_seen", side_effect=lock_conflict()) as advance:
            with patch("books.following.sleep", side_effect=deactivate):
                with self.assertRaises(Http404):
                    mark_update_seen(self.request(), self.book.pk)
        self.assertEqual(advance.call_count, 1)
        self.assertFalse(BookUpdateSeen.objects.exists())

    def test_locked_retries_are_bounded_and_return_busy_without_seen_record(self):
        with patch("books.following._advance_seen", side_effect=lock_conflict()) as advance:
            with patch("books.following.sleep") as pause:
                response = mark_update_seen(self.request(), self.book.pk)
        self.assertEqual(response.status_code, 409)
        self.assertIn(b"updates_busy", response.content)
        self.assertEqual(advance.call_count, 4)
        self.assertEqual(pause.call_count, 3)
        self.assertFalse(BookUpdateSeen.objects.exists())

    def test_retry_uses_latest_completed_snapshot_after_rollback(self):
        latest = self.chapter.updated_at + timedelta(hours=1)

        def newer_revision(_duration):
            self.assertFalse(connection.in_atomic_block)
            Chapter.objects.filter(pk=self.chapter.pk).update(updated_at=latest, published_at=latest)

        with patch("books.following._advance_seen", side_effect=[lock_conflict(), None]) as advance:
            with patch("books.following.sleep", side_effect=newer_revision):
                response = mark_update_seen(self.request(), self.book.pk)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(advance.call_args_list[0].args[2], self.chapter.updated_at)
        self.assertEqual(advance.call_args_list[1].args[2], latest)

    def test_retry_rechecks_visibility_when_book_becomes_private(self):
        with patch("books.following._advance_seen", side_effect=lock_conflict()) as advance:
            with patch("books.following.sleep", side_effect=lambda _duration: Book.objects.filter(pk=self.book.pk).update(is_public=False)):
                with self.assertRaises(Http404):
                    mark_update_seen(self.request(), self.book.pk)
        self.assertEqual(advance.call_count, 1)
        self.assertFalse(BookUpdateSeen.objects.exists())

    def test_unrelated_database_failures_are_not_treated_as_lock_conflicts(self):
        with patch("books.following._advance_seen", side_effect=OperationalError("server closed the connection unexpectedly")):
            with patch("books.following.sleep") as pause:
                with self.assertRaises(OperationalError):
                    mark_update_seen(self.request(), self.book.pk)
        pause.assert_not_called()
