"""首頁集合的版本化快取：命中不重算、寫入即失效、重讀仍重套公開與年齡權限。"""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from time import time
from unittest.mock import patch

from django.contrib.auth.models import AnonymousUser, update_last_login
from django.core.cache import cache
from django.db import connection, connections, transaction
from django.test import TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from accounts.models import User
from books.catalog_cache import (
    VERSION_KEY,
    bump_catalog_version,
    catalog_version,
    get_snapshot,
    set_snapshot,
)
from books.catalog_models import BookTag, BookTagLink
from books.chapter_publication import draft_publication_token, publish_chapter
from books.homepage import _build as build_home_collections
from books.homepage import home_collections
from books.models import Book, Chapter, Genre
from books.testing import publish_chapters


def _published_book(owner, title, **kwargs):
    book = Book.objects.create(owner=owner, title=title, is_public=True, **kwargs)
    publish_chapters(Chapter.objects.create(book=book, status=Chapter.Status.DONE, content="正文" * 20, word_count=40))
    return book


@override_settings(CATALOG_CACHE_SECONDS=120)
class CatalogCacheTests(TransactionTestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.author = User.objects.create_user(username="cache-author", birth_date="1990-01-01")
        self.reader = User.objects.create_user(username="cache-reader", birth_date="1990-01-01")
        self.minor = User.objects.create_user(username="cache-minor", birth_date="2015-01-01")
        self.restricted = Genre.objects.create(name="限制級分類", is_age_restricted=True)
        self.books = [_published_book(self.author, f"作品{index}") for index in range(3)]
        self.adult_only = _published_book(self.author, "限制級作品", genre=self.restricted)

    def test_home_collections_hit_the_cache_until_a_catalog_write_bumps_the_version(self):
        with override_settings(CATALOG_CACHE_SECONDS=0):
            with CaptureQueriesContext(connection) as cold:
                expected = home_collections(self.reader)
        first = home_collections(self.reader)
        with CaptureQueriesContext(connection) as warm:
            second = home_collections(self.reader)
        self.assertEqual([book.pk for book in first["featured"]], [book.pk for book in expected["featured"]])
        self.assertEqual([book.pk for book in second["featured"]], [book.pk for book in expected["featured"]])
        self.assertEqual([(g.pk, g.public_count) for g in second["home_genres"]], [(g.pk, g.public_count) for g in expected["home_genres"]])
        self.assertEqual((len(cold), len(warm)), (4, 2))
        version = catalog_version()
        self.books[0].title = "改名後的作品"
        self.books[0].save(update_fields=["title"])
        self.assertGreater(catalog_version(), version)

    def test_concurrent_misses_rebuild_once_per_age_group(self):
        ready = Barrier(4, timeout=10)

        def simultaneous_lookup(name, *, version=None):
            snapshot = get_snapshot(name, version=version)
            if version is None:  # 讓四個請求同時讀到空快取，鎖內的第二次查找不等待。
                ready.wait()
            return snapshot

        def fetch(user):
            try:
                return [book.pk for book in home_collections(user)["featured"]]
            finally:
                connections.close_all()

        users = [self.reader, self.minor, self.author, AnonymousUser()]
        with patch("books.homepage.get_snapshot", side_effect=simultaneous_lookup), patch(
            "books.homepage._build", wraps=build_home_collections,
        ) as build, ThreadPoolExecutor(max_workers=4) as pool:
            adult, minor, author, guest = pool.map(fetch, users)
        self.assertEqual(build.call_count, 2)
        self.assertEqual(adult, author)
        self.assertEqual(minor, guest)
        self.assertIn(self.adult_only.pk, adult)
        self.assertNotIn(self.adult_only.pk, guest)

    def test_drafts_and_tags_keep_the_snapshot_until_publication(self):
        book = self.books[0]
        home_collections(self.reader)
        version = catalog_version()
        draft = Chapter.objects.create(book=book, order=2, content="新章", word_count=2)
        draft.title = "下一章"
        draft.save(update_fields=["title"])
        link = BookTagLink.objects.create(book=book, tag=BookTag.objects.create(name="新標籤"))
        link.delete()
        self.assertEqual(catalog_version(), version)
        with self.assertNumQueries(2):
            home_collections(self.reader)
        publish_chapter(user=self.author, book_id=book.pk, chapter_id=draft.pk,
                        expected_token=draft_publication_token(draft))
        self.assertGreater(catalog_version(), version)
        latest = home_collections(self.reader)["featured"][0]
        self.assertEqual((latest.pk, latest.done_count), (book.pk, 2))

    def test_expiry_picks_up_publication_without_a_local_version_bump(self):
        book = Book.objects.create(owner=self.author, title="排程新書", is_public=True, genre=self.restricted)
        chapter = Chapter.objects.create(book=book, status=Chapter.Status.DONE, content="排程發布")
        before = home_collections(self.reader)
        version = catalog_version()
        # 模擬排程行程更新發布快照，網站行程的 LocMemCache 不會收到失效訊號。
        publish_chapters(chapter)
        self.assertEqual(catalog_version(), version)
        self.assertNotIn(book.pk, [b.pk for b in home_collections(self.reader)["featured"]])
        with patch("django.core.cache.backends.locmem.time") as clock:
            clock.time.return_value = time() + 121
            after = home_collections(self.reader)
        self.assertEqual(after["featured"][0].pk, book.pk)
        old_counts = {genre.pk: genre.public_count for genre in before["home_genres"]}
        new_counts = {genre.pk: genre.public_count for genre in after["home_genres"]}
        self.assertEqual(new_counts[self.restricted.pk], old_counts[self.restricted.pk] + 1)

    def test_cards_show_the_same_update_date_with_and_without_the_cache(self):
        """作品卡的「最近更新」是作品資料與最新發布章節取較晚者；命中快取時不能退回作品設定的修改日期。"""
        published = timezone.now() - timedelta(days=3)
        Book.objects.filter(pk=self.books[0].pk).update(updated_at=published - timedelta(days=90))
        Chapter.objects.filter(book=self.books[0]).update(published_at=published)
        with override_settings(CATALOG_CACHE_SECONDS=0):
            uncached = home_collections(self.reader)["featured"]
        home_collections(self.reader)
        cached = home_collections(self.reader)["featured"]
        dates = {book.pk: book.discovery_updated_at for book in uncached}
        self.assertEqual(dates[self.books[0].pk], published)
        self.assertEqual({book.pk: book.discovery_updated_at for book in cached}, dates)

    def test_logging_in_keeps_the_snapshot_but_deactivating_an_author_does_not(self):
        version = catalog_version()
        update_last_login(User, self.reader)
        self.author.set_password("Replacement-Password-2026!")
        self.author.save(update_fields=["password"])
        self.assertEqual(catalog_version(), version)
        self.author.is_active = False
        self.author.save(update_fields=["is_active"])
        self.assertGreater(catalog_version(), version)
        version = catalog_version()
        self.author.save()
        self.assertGreater(catalog_version(), version)

    def test_home_collections_show_new_publications_after_the_bump(self):
        home_collections(self.reader)
        newcomer = _published_book(self.author, "新上架")
        self.assertEqual(home_collections(self.reader)["featured"][0].pk, newcomer.pk)

    def test_cached_ids_never_leak_books_that_lost_visibility(self):
        self.assertIn(self.books[0].pk, [book.pk for book in home_collections(self.reader)["featured"]])
        version = catalog_version()
        Book.objects.filter(pk=self.books[0].pk).update(is_public=False)  # 直接 UPDATE，不觸發訊號
        self.assertEqual(catalog_version(), version)
        self.assertNotIn(self.books[0].pk, [book.pk for book in home_collections(self.reader)["featured"]])

    def test_cached_ids_recheck_age_author_and_published_chapters(self):
        home_collections(self.minor)
        version = catalog_version()
        Book.objects.filter(pk=self.books[0].pk).update(genre=self.restricted)
        Chapter.objects.filter(book=self.books[1]).update(published_at=None)
        self.assertEqual([book.pk for book in home_collections(AnonymousUser())["featured"]], [self.books[2].pk])
        User.objects.filter(pk=self.author.pk).update(is_active=False)
        result = home_collections(self.minor)
        self.assertEqual(catalog_version(), version)
        self.assertEqual(result["featured"] + result["long_books"] + result["featured_authors"], [])

    def test_age_groups_and_anonymous_visitors_get_separate_entries(self):
        adult_ids = [book.pk for book in home_collections(self.reader)["featured"]]
        minor_ids = [book.pk for book in home_collections(self.minor)["featured"]]
        anonymous_ids = [book.pk for book in home_collections(AnonymousUser())["featured"]]
        self.assertIn(self.adult_only.pk, adult_ids)
        self.assertNotIn(self.adult_only.pk, minor_ids)
        self.assertEqual(minor_ids, anonymous_ids)

    def test_zero_seconds_disables_snapshots_entirely(self):
        with override_settings(CATALOG_CACHE_SECONDS=0):
            set_snapshot("probe", {"ids": [1]})
            self.assertIsNone(get_snapshot("probe"))
        set_snapshot("probe", {"ids": [1]})
        self.assertEqual(get_snapshot("probe"), {"ids": [1]})

    def test_home_build_does_not_store_old_results_under_a_new_catalog_version(self):
        newcomer = None

        def build_then_publish(user):
            nonlocal newcomer
            result = build_home_collections(user)
            newcomer = _published_book(self.author, "建置途中上架")
            return result

        with patch("books.homepage._build", side_effect=build_then_publish):
            first = home_collections(self.reader)
        self.assertNotIn(newcomer.pk, [book.pk for book in first["featured"]])
        refreshed = home_collections(self.reader)
        self.assertEqual(refreshed["featured"][0].pk, newcomer.pk)

    def test_commit_invalidates_snapshots_rebuilt_before_the_write_was_visible(self):
        with transaction.atomic():
            Book.objects.create(owner=self.author, title="交易中新增的作品")
            version = catalog_version()
            # 模擬另一連線仍讀到提交前資料，卻已看到新快取版本的交錯。
            cache.set(f"books.catalog:{version}:probe", {"ids": []}, 120)
        self.assertGreater(catalog_version(), version)
        self.assertIsNone(get_snapshot("probe"))

    def test_transaction_reads_and_rollbacks_do_not_publish_uncommitted_snapshots(self):
        set_snapshot("existing", {"ids": [self.books[0].pk]})
        with self.assertRaises(RuntimeError):
            with transaction.atomic():
                self.assertIsNone(get_snapshot("existing"))
                set_snapshot("uncommitted", {"ids": [self.books[1].pk]})
                raise RuntimeError("rollback")
        self.assertIsNone(get_snapshot("uncommitted"))
        self.assertEqual(get_snapshot("existing"), {"ids": [self.books[0].pk]})

    def test_missing_version_key_is_initialized_when_bumped(self):
        cache.delete(VERSION_KEY)
        bump_catalog_version()
        self.assertGreater(catalog_version(), 1)

    def test_evicting_only_the_version_key_does_not_revive_old_snapshots(self):
        set_snapshot("probe", {"ids": [self.books[0].pk]})
        cache.delete(VERSION_KEY)
        self.assertIsNone(get_snapshot("probe"))
