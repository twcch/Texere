"""收藏與會員續讀的 HTTP 授權、資料生命週期及有界書櫃查詢。"""
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from threading import Event
from unittest.mock import patch

from django.core.cache import cache
from django.db import IntegrityError, connection, transaction
from django.test import Client, TestCase, TransactionTestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.models import User
from books.testing import publish_chapters

from .models import Book, Chapter, Genre
from .reader_models import BookBookmark, ReadingProgress


class ReaderLibraryTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.author = User.objects.create_user(username="library-author", birth_date="1990-01-01")
        cls.reader = User.objects.create_user(username="library-reader", birth_date="1990-01-01")
        cls.stranger = User.objects.create_user(username="library-stranger", birth_date="1990-01-01")
        cls.book = Book.objects.create(owner=cls.author, title="跨裝置閱讀", is_public=True)
        cls.first = publish_chapters(Chapter.objects.create(
            book=cls.book, order=1, title="第一章", content="正文不能出現在續讀 API。",
            status=Chapter.Status.DONE,
        ))
        cls.draft = Chapter.objects.create(book=cls.book, order=2, title="未完成私稿", content="私稿秘密")
        cls.last = publish_chapters(Chapter.objects.create(
            book=cls.book, order=3, title="第二章", content="另一段正文秘密。",
            status=Chapter.Status.DONE,
        ))
        cls.private = Book.objects.create(owner=cls.reader, title="我的私人作品")
        cls.private_chapter = publish_chapters(Chapter.objects.create(
            book=cls.private, order=1, title="私人章", status=Chapter.Status.DONE,
        ))

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.client.force_login(self.reader)

    def bookmark(self, state="1", book=None, **kwargs):
        return self.client.post(reverse("books:bookmark", args=[(book or self.book).pk]), {
            "bookmarked": state, **kwargs,
        })

    def progress(self, method="get", book=None, data=None):
        url = reverse("api:reading_progress", args=[(book or self.book).pk])
        if data is None:
            return getattr(self.client, method)(url)
        return getattr(self.client, method)(url, json.dumps(data), content_type="application/json")

    def put(self, chapter=None, ratio=0.4, book=None):
        return self.progress("put", book=book, data={"chapterId": str((chapter or self.first).pk), "ratio": ratio})


class BookmarkTests(ReaderLibraryTestCase):
    def test_explicit_set_is_idempotent_and_removal_is_member_specific(self):
        other = BookBookmark.objects.create(user=self.stranger, book=self.book)
        for _ in range(2):
            self.assertRedirects(self.bookmark(), reverse("books:reading_library"))
        self.assertEqual(BookBookmark.objects.filter(user=self.reader, book=self.book).count(), 1)
        for _ in range(2):
            self.assertEqual(self.bookmark("0").status_code, 302)
        self.assertFalse(BookBookmark.objects.filter(user=self.reader).exists())
        self.assertTrue(BookBookmark.objects.filter(pk=other.pk).exists())

    def test_invalid_state_and_external_return_url_cannot_toggle_or_redirect_away(self):
        for state in ("", "true", "toggle", "2"):
            self.assertEqual(self.bookmark(state).status_code, 400)
        self.assertFalse(BookBookmark.objects.filter(user=self.reader).exists())
        for target in ("https://evil.test/", "//evil.test/", "\\\\evil.test/"):
            response = self.bookmark(next=target)
            self.assertEqual(response["Location"], reverse("books:reading_library"))
        safe = reverse("books:reader", args=[self.book.pk])
        self.assertEqual(self.bookmark(next=safe)["Location"], safe)

    def test_private_owner_can_collect_and_read_but_other_members_get_404(self):
        self.assertEqual(self.bookmark(book=self.private).status_code, 302)
        self.assertEqual(self.put(self.private_chapter, book=self.private).status_code, 200)
        self.assertContains(self.client.get(reverse("books:reading_library")), self.private.title)
        self.client.force_login(self.stranger)
        self.assertEqual(self.bookmark(book=self.private).status_code, 404)
        for method in ("get", "delete"):
            self.assertEqual(self.progress(method, self.private).status_code, 404)
        self.assertEqual(self.put(self.private_chapter, book=self.private).status_code, 404)

    def test_login_and_csrf_are_required_for_member_mutations(self):
        self.client.logout()
        self.assertEqual(self.bookmark().status_code, 302)
        self.assertEqual(self.progress().status_code, 401)
        self.assertFalse(BookBookmark.objects.exists())
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.reader)
        bookmark_url = reverse("books:bookmark", args=[self.book.pk])
        api_url = reverse("api:reading_progress", args=[self.book.pk])
        self.assertEqual(strict.post(bookmark_url, {"bookmarked": "1"}).status_code, 403)
        self.assertEqual(strict.put(api_url, {"chapterId": self.first.pk, "ratio": 0.4}, content_type="application/json").status_code, 403)
        self.assertEqual(strict.delete(api_url).status_code, 403)
        self.assertEqual(strict.get(api_url).status_code, 200)

    def test_member_reader_exposes_sync_token_and_explicit_bookmark_form(self):
        url = reverse("books:reader", args=[self.book.pk])
        response = self.client.get(url)
        self.assertContains(response, f'data-reading-sync-url="{reverse("api:reading_progress", args=[self.book.pk])}"')
        self.assertContains(response, "data-reading-sync-token")
        self.assertContains(response, 'name="bookmarked" value="1"')
        self.assertFalse(ReadingProgress.objects.exists())
        self.bookmark()
        self.assertContains(self.client.get(url), 'name="bookmarked" value="0"')
        self.client.logout()
        response = self.client.get(url)
        self.assertContains(response, 'data-reading-sync-url=""')
        self.assertNotContains(response, "data-reading-sync-token")


class MemberProgressTests(ReaderLibraryTestCase):
    def test_stale_devices_cannot_write_or_clear_a_newer_position_without_confirmation(self):
        url = reverse("api:reading_progress", args=[self.book.pk])

        def save(chapter, version):
            return self.client.put(
                url, {"chapterId": chapter.pk, "ratio": 0.7}, content_type="application/json",
                headers={"X-Reading-Version": version},
            )

        first = save(self.first, "empty").json()["progress"]
        self.assertEqual(save(self.last, "empty").status_code, 409)
        next_position = save(self.last, first["updatedAt"]).json()["progress"]
        for response in (
            save(self.first, first["updatedAt"]),
            self.client.delete(url, headers={"X-Reading-Version": first["updatedAt"]}),
        ):
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.json()["error"]["code"], "reading_progress_conflict")
        self.assertEqual(self.progress().json()["progress"], next_position)
        clear = self.client.delete(url, headers={"X-Reading-Version": next_position["updatedAt"]})
        self.assertEqual(clear.json(), {"progress": None})
        self.assertEqual(save(self.last, next_position["updatedAt"]).status_code, 409)
        self.assertFalse(ReadingProgress.objects.exists())

    def test_changed_visibility_precedes_progress_version_check(self):
        self.put(self.first)
        self.book.is_public = False
        self.book.save(update_fields=["is_public"])
        response = self.client.delete(
            reverse("api:reading_progress", args=[self.book.pk]), headers={"X-Reading-Version": "empty"},
        )
        self.assertEqual(response.status_code, 404)
        self.assertTrue(ReadingProgress.objects.filter(user=self.reader).exists())

    def test_put_returns_only_the_saved_position_without_loading_the_whole_directory(self):
        Chapter.objects.bulk_create([
            Chapter(book=self.book, order=n, published_at=self.first.published_at)
            for n in range(4, 104)
        ])
        Chapter.objects.filter(pk=self.last.pk).update(order=104)
        for number in (102, 101):
            with patch.object(Chapter, "from_db", wraps=Chapter.from_db) as loaded:
                response = self.put(self.last, ratio=number / 200)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(set(response.json()), {"progress"})
            self.assertLessEqual(loaded.call_count, 1)
            saved = response.json()["progress"]
            self.assertEqual(saved["url"], reverse("books:reader_chapter", args=[self.book.pk, number]))
            self.assertEqual(saved["ratio"], number / 200)
            self.assertEqual(saved, self.progress().json()["progress"])
            Chapter.objects.filter(pk=self.first.pk).update(order=105)

    def test_progress_is_member_specific_body_free_and_repeated_put_updates_one_row(self):
        ReadingProgress.objects.create(user=self.stranger, book=self.book, chapter=self.last, ratio=0.9)
        self.assertIsNone(self.progress().json()["progress"])
        for ratio in (0.2, 0.6):
            response = self.put(self.last, ratio)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["progress"]["ratio"], ratio)
        rows = ReadingProgress.objects.filter(user=self.reader, book=self.book)
        self.assertEqual(rows.count(), 1)
        self.assertEqual(rows.get().chapter_id, self.last.pk)
        result = self.progress()
        self.assertEqual(set(result.json()), {"progress", "chapterIds"})
        self.assertEqual(set(result.json()["progress"]), {"chapterId", "ratio", "updatedAt", "url"})
        self.assertEqual(result.json()["chapterIds"], [str(self.first.pk), str(self.last.pk)])
        for secret in (self.first.content, self.last.content, self.draft.title, self.draft.content):
            self.assertNotContains(result, secret)
        self.assertIn("no-store", result["Cache-Control"])
        self.assertEqual(self.progress("delete").json(), {"progress": None})
        self.assertFalse(rows.exists())
        self.assertTrue(ReadingProgress.objects.filter(user=self.stranger).exists())

    def test_progress_url_uses_current_completed_chapter_order_without_saved_urls(self):
        self.put(self.last)
        self.assertEqual(self.progress().json()["progress"]["url"], reverse("books:reader_chapter", args=[self.book.pk, 2]))
        Chapter.objects.filter(pk=self.first.pk).update(order=4)
        self.assertEqual(self.progress().json()["progress"]["url"], reverse("books:reader_chapter", args=[self.book.pk, 1]))
        self.assertNotIn("url", {field.name for field in ReadingProgress._meta.fields})
        self.assertNotIn("content", {field.name for field in ReadingProgress._meta.fields})

    def test_foreign_draft_and_generating_chapters_cannot_replace_progress(self):
        self.put(self.first)
        for chapter in (self.private_chapter, self.draft):
            self.assertEqual(self.put(chapter).status_code, 404)
        Chapter.objects.filter(pk=self.draft.pk).update(status=Chapter.Status.GENERATING)
        self.assertEqual(self.put(self.draft).status_code, 404)
        self.assertEqual(ReadingProgress.objects.get(user=self.reader, book=self.book).chapter_id, self.first.pk)

    def test_malformed_ratios_ids_extra_body_and_unsupported_methods_preserve_existing_position(self):
        self.put()
        invalid = [True, None, "0.4", -0.1, 1.1, float("nan"), float("inf"), 10**1000]
        for ratio in invalid:
            with self.subTest(ratio=str(ratio)[:30]):
                self.assertEqual(self.put(ratio=ratio).status_code, 400)
        for chapter_id in (True, "0", "-1", "bad", "9223372036854775808"):
            self.assertEqual(self.progress("put", data={"chapterId": chapter_id, "ratio": 0.4}).status_code, 400)
        for payload in ({"chapterId": str(self.first.pk)}, {"chapterId": str(self.first.pk), "ratio": 0.4, "content": "secret"}, [], None):
            if payload is None:
                response = self.progress("put", data="invalid")
            else:
                response = self.progress("put", data=payload)
            self.assertEqual(response.status_code, 400)
        for method in ("post", "patch"):
            self.assertEqual(self.progress(method).status_code, 405)
        self.assertEqual(ReadingProgress.objects.get(user=self.reader, book=self.book).ratio, 0.4)

    def test_unpublished_chapter_never_overwrites_complete_position_until_it_is_published(self):
        self.put(self.last)
        # 作者本人也一樣：續讀只記錄讀者看得到的發布章節，不記錄草稿。
        for user in (self.reader, self.author):
            self.client.force_login(user)
            self.assertEqual(self.put(self.draft).status_code, 404)
            self.assertEqual(self.progress().json()["chapterIds"], [str(self.first.pk), str(self.last.pk)])
        self.assertEqual(ReadingProgress.objects.get(user=self.reader, book=self.book).chapter_id, self.last.pk)
        self.assertFalse(ReadingProgress.objects.filter(user=self.author).exists())
        Chapter.objects.filter(pk=self.draft.pk).update(status=Chapter.Status.DONE)
        publish_chapters(Chapter.objects.get(pk=self.draft.pk))
        self.client.force_login(self.reader)
        self.assertEqual(self.put(self.draft).status_code, 200)
        self.assertEqual(self.progress().json()["chapterIds"], [str(self.first.pk), str(self.draft.pk), str(self.last.pk)])
        self.assertEqual(self.progress().json()["progress"]["url"], reverse("books:reader_chapter", args=[self.book.pk, 2]))
        self.client.force_login(self.stranger)
        self.assertEqual(self.put(self.draft).status_code, 200)

    def test_new_age_restriction_deleted_chapter_and_changed_privacy_never_offer_invalid_resume(self):
        self.put()
        genre = Genre.objects.create(name="續讀後改限制級", is_age_restricted=True)
        Book.objects.filter(pk=self.book.pk).update(genre=genre)
        User.objects.filter(pk=self.reader.pk).update(birth_date=date(2015, 1, 1))
        self.assertEqual(self.progress().status_code, 403)
        recent = self.client.get(reverse("books:reading_library"), {"tab": "recent"})
        self.assertEqual(recent.context["page_obj"].paginator.count, 0)
        self.assertEqual(recent.context["reading_cards"], [])
        Book.objects.filter(pk=self.book.pk).update(genre=None)
        self.assertIsNotNone(self.progress().json()["progress"])
        self.first.delete()
        self.assertIsNone(ReadingProgress.objects.get(user=self.reader, book=self.book).chapter_id)
        self.assertIsNone(self.progress().json()["progress"])
        self.assertEqual(self.client.get(reverse("books:reading_library"), {"tab": "recent"}).context["page_obj"].paginator.count, 0)
        self.bookmark()
        Book.objects.filter(pk=self.book.pk).update(is_public=False)
        self.assertEqual(self.progress().status_code, 404)
        self.assertEqual(self.client.get(reverse("books:reading_library")).context["reading_cards"], [])

    def test_database_enforces_unique_member_book_and_ratio_bounds(self):
        self.put()
        BookBookmark.objects.create(user=self.reader, book=self.book)
        operations = [
            lambda: ReadingProgress.objects.create(user=self.reader, book=self.book, chapter=self.first),
            lambda: BookBookmark.objects.create(user=self.reader, book=self.book),
            lambda: ReadingProgress.objects.filter(user=self.reader).update(ratio=1.5),
        ]
        for operation in operations:
            with self.assertRaises(IntegrityError), transaction.atomic():
                operation()

    def test_deleting_a_book_removes_its_member_records(self):
        self.bookmark()
        self.put()
        self.book.delete()
        self.assertFalse(BookBookmark.objects.filter(user=self.reader).exists())
        self.assertFalse(ReadingProgress.objects.filter(user=self.reader).exists())


class LibraryAgeTests(ReaderLibraryTestCase):
    def test_twentieth_birthday_uses_existing_age_rule_for_bookmarks_and_progress(self):
        genre = Genre.objects.create(name="成年閱讀分類", is_age_restricted=True)
        Book.objects.filter(pk=self.book.pk).update(genre=genre)
        User.objects.filter(pk=self.reader.pk).update(birth_date=date(2006, 10, 5))
        with patch("accounts.models.timezone.localdate", return_value=date(2026, 10, 4)):
            self.assertEqual(self.bookmark().status_code, 403)
            self.assertEqual(self.put().status_code, 403)
        with patch("accounts.models.timezone.localdate", return_value=date(2026, 10, 5)):
            self.assertEqual(self.bookmark().status_code, 302)
            self.assertEqual(self.put().status_code, 200)

    def test_age_changes_filter_saved_books_and_block_direct_mutation_even_for_author(self):
        self.bookmark()
        self.put()
        genre = Genre.objects.create(name="測試限制級", is_age_restricted=True)
        Book.objects.filter(pk=self.book.pk).update(genre=genre)
        User.objects.filter(pk=self.reader.pk).update(birth_date=date(2007, 1, 1), is_staff=True)
        with patch("accounts.models.timezone.localdate", return_value=date(2026, 10, 5)):
            for tab in ("bookmarks", "recent"):
                response = self.client.get(reverse("books:reading_library"), {"tab": tab})
                self.assertEqual(response.context["page_obj"].paginator.count, 0)
                self.assertNotContains(response, self.book.title)
            self.assertEqual(self.bookmark().status_code, 403)
            for method in ("get", "delete"):
                self.assertEqual(self.progress(method).status_code, 403)
            self.assertEqual(self.put().status_code, 403)
            Book.objects.filter(pk=self.book.pk).update(owner=self.reader)
            self.assertEqual(self.put().status_code, 403)
            self.assertEqual(self.bookmark().status_code, 403)
        self.assertTrue(ReadingProgress.objects.filter(user=self.reader).exists())


class ProgressLockTests(TransactionTestCase):
    """以兩條真實連線驗證：等寫入權時分類被換掉，年齡檢查看的是換掉之後的分類。"""

    def test_a_genre_changed_while_waiting_for_the_lock_still_blocks_minors(self):
        cache.clear()
        self.addCleanup(cache.clear)
        author = User.objects.create_user(username="lock-author", birth_date="1990-01-01")
        minor = User.objects.create_user(username="lock-minor", birth_date=date(2015, 1, 1))
        restricted = [Genre.objects.create(name=f"限制級 {index}", is_age_restricted=True) for index in range(2)]
        book = Book.objects.create(owner=author, title="等鎖作品", is_public=True)
        chapter = publish_chapters(Chapter.objects.create(book=book, title="第一章", status=Chapter.Status.DONE))

        # 登入會寫入 session，必須在另一條連線取得寫入權前完成。
        client = Client()
        client.force_login(minor)

        def save_progress(waiting):
            def observe_begin(execute, sql, params, many, context):
                if sql == "BEGIN IMMEDIATE":
                    waiting.set()
                return execute(sql, params, many, context)

            try:
                with connection.execute_wrapper(observe_begin):
                    return client.put(
                        reverse("api:reading_progress", args=[book.pk]),
                        {"chapterId": str(chapter.pk), "ratio": 0.4}, content_type="application/json",
                    ).status_code
            finally:
                connection.close()

        for before, after in ((Genre.objects.create(name="一般"), restricted[0]), restricted):
            Book.objects.filter(pk=book.pk).update(genre=before)
            with self.subTest(before=before.name), ThreadPoolExecutor(max_workers=1) as pool:
                waiting = Event()
                with transaction.atomic():
                    Book.objects.filter(pk=book.pk).update(genre=after)
                    job = pool.submit(save_progress, waiting)
                    self.assertTrue(waiting.wait(timeout=5))
                    with self.assertRaises(TimeoutError):
                        job.result(timeout=0.05)
                self.assertEqual(job.result(timeout=10), 403)
                self.assertFalse(ReadingProgress.objects.exists())


class LibraryPaginationTests(ReaderLibraryTestCase):
    def test_only_resume_chapter_is_loaded_as_book_grows_and_published_rank_stays_correct(self):
        BookBookmark.objects.create(user=self.reader, book=self.book)
        ReadingProgress.objects.create(user=self.reader, book=self.book, chapter=self.last, ratio=0.4)
        Chapter.objects.filter(pk=self.last.pk).update(order=200, title="未發布的新章名")
        url = reverse("books:reading_library")
        counts = []
        for extra in (0, 50):
            if extra:
                Chapter.objects.bulk_create([
                    Chapter(
                        book=self.book, order=index + 4, status=Chapter.Status.DONE,
                        published_at=self.first.published_at, published_title=f"前面的發布章 {index}",
                        content="不載入草稿正文", published_content="不載入發布正文",
                    ) for index in range(extra)
                ])
            self.client.get(url)
            with patch.object(Chapter, "from_db", wraps=Chapter.from_db) as loaded, CaptureQueriesContext(connection) as queries:
                response = self.client.get(url)
            self.assertEqual(loaded.call_count, 1)
            card = response.context["reading_cards"][0]
            self.assertEqual(card["chapter"].pk, self.last.pk)
            self.assertEqual(card["chapter"].title, self.last.published_title)
            self.assertEqual(card["read_url"], reverse("books:reader_chapter", args=[self.book.pk, extra + 2]) + "?resume=1")
            self.assertEqual(card["ratio_percent"], 40)
            counts.append(len(queries))
            for query in queries:
                for field in ("content", "published_content", "prompt"):
                    self.assertNotIn(f'"books_chapter"."{field}"', query["sql"])
                self.assertNotIn('"books_book"."global_prompt"', query["sql"])
        self.assertEqual(counts[0], counts[1])

    def make_books(self, count, *, public=True, progress=False):
        rows = []
        for index in range(count):
            book = Book.objects.create(owner=self.author, title=f"閱讀分頁 {index}", is_public=public)
            chapter = publish_chapters(Chapter.objects.create(book=book, order=1, title=f"完成章 {index}", status=Chapter.Status.DONE))
            BookBookmark.objects.create(user=self.reader, book=book)
            if progress:
                ReadingProgress.objects.create(user=self.reader, book=book, chapter=chapter, ratio=0.4)
            rows.append(book)
        return rows

    def test_thirty_bookmarks_have_bounded_disjoint_pages_and_ssr_removal(self):
        self.make_books(30)
        url = reverse("books:reading_library")
        pages = [self.client.get(url, {"page": number}) for number in (1, 2, 3)]
        ids = [{card["book"].pk for card in response.context["reading_cards"]} for response in pages]
        self.assertEqual([len(group) for group in ids], [12, 12, 6])
        self.assertFalse(ids[0] & ids[1])
        self.assertEqual(len(set.union(*ids)), 30)
        for response in pages:
            self.assertEqual(response.context["page_obj"].paginator.count, 30)
            self.assertContains(response, 'name="bookmarked" value="0"')
            self.assertContains(response, 'name="csrfmiddlewaretoken"')
        self.assertContains(pages[0], '?tab=bookmarks&amp;page=2')
        card = pages[1].context["reading_cards"][0]
        self.assertEqual(self.bookmark("0", card["book"], next=url + "?page=2")["Location"], url + "?page=2")

    def test_recent_authorization_filters_before_pagination_so_last_page_is_not_empty(self):
        valid = self.make_books(13, progress=True)
        # 別人的私人作品即使留有舊的收藏與進度，也要在分頁前就被排除。
        self.make_books(18, public=False, progress=True)
        url = reverse("books:reading_library")
        first = self.client.get(url, {"tab": "recent", "page": 1})
        second = self.client.get(url, {"tab": "recent", "page": 2})
        self.assertEqual(first.context["page_obj"].paginator.count, 13)
        self.assertEqual(len(first.context["reading_cards"]), 12)
        self.assertEqual(len(second.context["reading_cards"]), 1)
        ids = {card["book"].pk for response in (first, second) for card in response.context["reading_cards"]}
        self.assertEqual(ids, {book.pk for book in valid})
        self.assertContains(first, '?tab=recent&amp;page=2')

    def test_recent_sorts_only_by_this_members_valid_progress(self):
        first, second = self.make_books(2, progress=True)
        ReadingProgress.objects.create(
            user=self.stranger, book=first, chapter=first.published_chapters().get(), ratio=0.9,
        )
        # 失效或指向別本書的進度不得產生卡片。
        ReadingProgress.objects.create(user=self.reader, book=self.book, chapter=self.private_chapter, ratio=0.7)
        page = self.client.get(reverse("books:reading_library"), {"tab": "recent"})
        self.assertEqual(page.context["page_obj"].paginator.count, 2)
        cards = page.context["reading_cards"]
        self.assertEqual([(card["book"], card["ratio_percent"]) for card in cards], [(second, 40), (first, 40)])

    def test_bookmark_page_query_count_is_fixed_for_five_and_thirty_books_without_body_reads(self):
        self.make_books(5, progress=True)
        url = reverse("books:reading_library")
        self.client.get(url)
        with CaptureQueriesContext(connection) as small:
            response = self.client.get(url)
        self.assertEqual(len(response.context["reading_cards"]), 5)
        self.make_books(25, progress=True)
        self.client.get(url)
        with CaptureQueriesContext(connection) as large:
            response = self.client.get(url)
        self.assertEqual(len(response.context["reading_cards"]), 12)
        self.assertEqual(len(small), len(large))
        self.assertLessEqual(len(large), 10)
        for query in large:
            self.assertNotIn('"books_chapter"."content"', query["sql"])
        self.assertEqual(sum('FROM "accounts_user"' in row["sql"] for row in large), 1)
