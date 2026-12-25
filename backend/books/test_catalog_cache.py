"""首頁集合的版本化快取：命中不重算、寫入即失效、重讀仍重套公開與年齡權限。"""
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth.models import AnonymousUser, update_last_login
from django.core.cache import cache
from django.db import connection, transaction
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
        self.assertLess(len(warm), len(cold))
        version = catalog_version()
        self.books[0].title = "改名後的作品"
        self.books[0].save(update_fields=["title"])
        self.assertGreater(catalog_version(), version)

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
