"""批次排序的寫入成本、唯一章次與出場關聯輸入邊界。"""
import json
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import IntegrityError, connection
from django.db.models.query import QuerySet
from django.test import RequestFactory, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from .endpoints.chapters import _delete_chapter
from .models import Book, Chapter, Character, Genre, LlmModel, Prop


class BatchOrderingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.author = get_user_model().objects.create_user(birth_date="1990-01-01", username="batch-order-author")
        cls.book = Book.objects.create(owner=cls.author, title="批次排序")

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.client.force_login(self.author)

    def reorder(self, endpoint, ids, *, book=True):
        url = reverse(endpoint, args=[self.book.pk] if book else [])
        return self.client.put(url, {"ids": ids}, content_type="application/json")

    def table_updates(self, queries, model):
        prefix = f'UPDATE {connection.ops.quote_name(model._meta.db_table)} '
        return [query["sql"] for query in queries if query["sql"].startswith(prefix)]

    def test_batch_volumes_only_change_selected_chapters_and_can_be_cleared(self):
        first, second, last = Chapter.objects.bulk_create([
            Chapter(book=self.book, order=i, content="保留正文") for i in range(1, 4)
        ])
        url = reverse("api:chapter_volumes", args=[self.book.pk])
        ids = [first.pk, last.pk]
        for name in ("　卷一　", ""):
            with CaptureQueriesContext(connection) as queries:
                result = self.client.post(url, {"chapter_ids": ids, "volume": name}, content_type="application/json")
            self.assertEqual(result.status_code, 200)
            self.assertEqual(len(self.table_updates(queries, Chapter)), 1)
            self.assertEqual(result.json(), {"chapter_ids": ids, "volume": name.strip()})
            self.assertEqual(list(self.book.chapters.values_list("pk", "volume", "content")), [
                (first.pk, name.strip(), "保留正文"), (second.pk, "", "保留正文"), (last.pk, name.strip(), "保留正文"),
            ])

    def test_bad_volume_requests_are_atomic_and_cannot_target_other_books(self):
        first = Chapter.objects.create(book=self.book, order=1)
        other = Book.objects.create(owner=self.author, title="另一本")
        unrelated = Chapter.objects.create(book=other, order=1)
        url = reverse("api:chapter_volumes", args=[self.book.pk])
        for ids, name in (
            ([first.pk, unrelated.pk], "卷一"), ([], "卷一"), ([first.pk, first.pk], "卷一"),
            ([first.pk], None), ([first.pk], "正文\n換行"), ([first.pk], "字" * 61),
        ):
            with self.subTest(ids=ids, name=name):
                result = self.client.post(url, {"chapter_ids": ids, "volume": name}, content_type="application/json")
                self.assertEqual(result.status_code, 400)
                self.assertFalse(Chapter.objects.exclude(volume="").exists())
        self.client.force_login(get_user_model().objects.create_user(username="outsider", birth_date="1991-01-01"))
        result = self.client.post(url, {"chapter_ids": [first.pk], "volume": "卷一"}, content_type="application/json")
        self.assertEqual(result.status_code, 404)

    def test_shelf_order_is_one_batch_and_preserves_update_times(self):
        books = [self.book] + Book.objects.bulk_create([
            Book(owner=self.author, title=f"作品 {number}") for number in range(24)
        ])
        timestamps = dict(self.author.books.values_list("pk", "updated_at"))
        ids = [book.pk for book in reversed(books)]

        with CaptureQueriesContext(connection) as queries:
            response = self.reorder("api:book_order", ids, book=False)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ids": ids})
        self.assertEqual(len(self.table_updates(queries, Book)), 1)
        self.assertEqual(
            list(self.author.books.order_by("sort_order").values_list("pk", flat=True)), ids,
        )
        self.assertEqual(dict(self.author.books.values_list("pk", "updated_at")), timestamps)

    def test_character_order_is_one_batch_and_leaves_the_lead_untouched(self):
        lead = Character.objects.create(book=self.book, name="主角", role="lead", sort_order=42)
        characters = Character.objects.bulk_create([
            Character(book=self.book, name=f"角色 {number}", role="main")
            for number in range(25)
        ])
        ids = [character.pk for character in reversed(characters)]

        with CaptureQueriesContext(connection) as queries:
            response = self.reorder("api:character_order", ids)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ids": ids})
        self.assertEqual(len(self.table_updates(queries, Character)), 1)
        self.assertEqual(
            list(self.book.characters.filter(role="main").values_list("pk", flat=True)), ids,
        )
        lead.refresh_from_db()
        self.assertEqual(lead.sort_order, 42)

    def test_prop_order_is_one_batch(self):
        props = Prop.objects.bulk_create([
            Prop(book=self.book, name=f"物件 {number}") for number in range(25)
        ])
        ids = [prop.pk for prop in reversed(props)]

        with CaptureQueriesContext(connection) as queries:
            response = self.reorder("api:prop_order", ids)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ids": ids})
        self.assertEqual(len(self.table_updates(queries, Prop)), 1)
        self.assertEqual(list(self.book.props.values_list("pk", flat=True)), ids)

    def test_chapter_order_uses_two_updates_and_preserves_content(self):
        chapters = Chapter.objects.bulk_create([
            Chapter(book=self.book, order=number, content=f"第 {number} 章原稿")
            for number in range(1, 26)
        ])
        originals = list(self.book.chapters.order_by("pk").values_list(
            "pk", "content", "updated_at",
        ))
        ids = [chapter.pk for chapter in reversed(chapters)]

        with CaptureQueriesContext(connection) as queries:
            response = self.reorder("api:chapter_order", ids)

        self.assertEqual(response.status_code, 200)
        self.assertEqual([row["id"] for row in response.json()["chapters"]], ids)
        self.assertEqual(len(self.table_updates(queries, Chapter)), 2)
        self.assertEqual(
            list(self.book.chapters.values_list("pk", "order")),
            [(pk, order) for order, pk in enumerate(ids, start=1)],
        )
        self.assertEqual(
            list(self.book.chapters.order_by("pk").values_list("pk", "content", "updated_at")),
            originals,
        )

    def test_sparse_chapter_positions_do_not_collide_during_temporary_shift(self):
        # 舊位移量為 len(ids) + 100000；此資料會在第一列移動時撞到第二列。
        first = Chapter.objects.create(book=self.book, order=1)
        second = Chapter.objects.create(book=self.book, order=100_003)

        response = self.reorder("api:chapter_order", [second.pk, first.pk])

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            list(self.book.chapters.values_list("pk", "order")),
            [(second.pk, 1), (first.pk, 2)],
        )

    def test_chapter_order_can_span_multiple_database_batches(self):
        chapters = Chapter.objects.bulk_create([
            Chapter(book=self.book, order=number) for number in range(1, 701)
        ])
        ids = [chapter.pk for chapter in reversed(chapters)]

        with CaptureQueriesContext(connection) as queries:
            response = self.reorder("api:chapter_order", ids)

        self.assertEqual(response.status_code, 200)
        self.assertLess(len(self.table_updates(queries, Chapter)), 10)
        self.assertEqual(
            list(self.book.chapters.values_list("pk", "order")),
            [(pk, order) for order, pk in enumerate(ids, start=1)],
        )

    def test_a_failed_final_chapter_write_rolls_back_temporary_positions(self):
        first = Chapter.objects.create(book=self.book, order=1)
        second = Chapter.objects.create(book=self.book, order=2)

        with patch("books.endpoints.chapters.update_order", side_effect=IntegrityError):
            with self.assertRaises(IntegrityError):
                self.reorder("api:chapter_order", [second.pk, first.pk])

        self.assertEqual(
            list(self.book.chapters.values_list("pk", "order")),
            [(first.pk, 1), (second.pk, 2)],
        )

    def test_chapter_deletion_has_constant_queries_and_preserves_other_drafts(self):
        # 先暖好全站設定與文案快取，再比較章數成長前後的請求成本。
        self.client.get(reverse("books:my_books"))
        counts = []
        for size in (5, 75):
            book = Book.objects.create(owner=self.author, title=f"刪章測試 {size}")
            chapters = Chapter.objects.bulk_create([
                Chapter(
                    book=book, order=number, content=f"第 {number} 章原稿" * 1000,
                    prompt=f"第 {number} 章提示", word_count=number,
                    status=Chapter.Status.GENERATING if number == size else Chapter.Status.DONE,
                )
                for number in range(1, size + 1)
            ])
            deleted = chapters[1]
            kept = book.chapters.exclude(pk=deleted.pk).order_by("pk")
            fields = ("pk", "content", "prompt", "word_count", "status", "updated_at")
            originals = list(kept.values_list(*fields))

            with CaptureQueriesContext(connection) as queries:
                response = self.client.delete(
                    reverse("api:chapter", args=[book.pk, deleted.pk]),
                )

            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["next"], reverse(
                "books:studio_chapter", args=[book.pk, chapters[0].pk],
            ))
            self.assertEqual(len(self.table_updates(queries, Chapter)), 2)
            self.assertEqual(list(kept.values_list(*fields)), originals)
            self.assertEqual(list(book.chapters.values_list("pk", "order")), [
                (chapter.pk, chapter.order if chapter.order < deleted.order else chapter.order - 1)
                for chapter in chapters if chapter.pk != deleted.pk
            ])
            # 擁有權查核可讀當前章節；補洞與尋找鄰章不應查任何其他章節的正文。
            body_queries = [
                query["sql"] for query in queries
                if query["sql"].startswith("SELECT") and '"books_chapter"."content"' in query["sql"]
            ]
            self.assertTrue(all(
                f'"books_chapter"."id" = {deleted.pk}' in sql
                or f'"books_chapter"."id" IN ({deleted.pk})' in sql
                for sql in body_queries
            ))
            counts.append(len(queries))
        self.assertEqual(counts[0], counts[1])

    def test_deleting_first_sparse_chapter_keeps_gaps_and_navigates_to_next(self):
        first = Chapter.objects.create(book=self.book, order=1)
        second = Chapter.objects.create(book=self.book, order=3)
        third = Chapter.objects.create(book=self.book, order=100_003)

        response = self.client.delete(reverse("api:chapter", args=[self.book.pk, first.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["next"], reverse(
            "books:studio_chapter", args=[self.book.pk, second.pk],
        ))
        self.assertEqual(list(self.book.chapters.values_list("pk", "order")), [
            (second.pk, 2), (third.pk, 100_002),
        ])

    def test_deletion_reloads_order_after_another_request_reorders_the_chapter(self):
        first = Chapter.objects.create(book=self.book, order=1)
        stale_second = Chapter.objects.create(book=self.book, order=2)
        third = Chapter.objects.create(book=self.book, order=3)
        # 模擬擁有權查核與刪除交易之間，另一個請求將前兩章互換。
        Chapter.objects.filter(pk=first.pk).update(order=4)
        Chapter.objects.filter(pk=stale_second.pk).update(order=1)
        Chapter.objects.filter(pk=first.pk).update(order=2)
        request = RequestFactory().delete("/")
        request.user = self.author

        response = _delete_chapter(request, stale_second)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(self.book.chapters.values_list("pk", "order")), [
            (first.pk, 1), (third.pk, 2),
        ])
        self.assertEqual(json.loads(response.content)["next"], reverse(
            "books:studio_chapter", args=[self.book.pk, first.pk],
        ))

    def test_new_generation_claim_after_owner_check_prevents_deletion_and_compaction(self):
        stale_first = Chapter.objects.create(book=self.book, order=1)
        second = Chapter.objects.create(book=self.book, order=2)
        Chapter.objects.filter(pk=stale_first.pk).update(
            status=Chapter.Status.GENERATING, generation_token="newer-claim",
        )
        request = RequestFactory().delete("/")
        request.user = self.author

        response = _delete_chapter(request, stale_first)

        self.assertEqual(response.status_code, 409)
        self.assertEqual(json.loads(response.content)["error"]["code"], "chapter_busy")
        self.assertEqual(list(self.book.chapters.values_list("pk", "order")), [
            (stale_first.pk, 1), (second.pk, 2),
        ])
        stale_first.refresh_from_db()
        self.assertEqual((stale_first.status, stale_first.generation_token), (
            Chapter.Status.GENERATING, "newer-claim",
        ))

    def test_failed_chapter_compaction_rolls_back_deletion_and_temporary_positions(self):
        first = Chapter.objects.create(book=self.book, order=1)
        second = Chapter.objects.create(book=self.book, order=2)
        original_update = QuerySet.update
        chapter_updates = 0

        def fail_final_update(queryset, **values):
            nonlocal chapter_updates
            if queryset.model is Chapter and "order" in values:
                chapter_updates += 1
                if chapter_updates == 2:
                    raise IntegrityError("章次寫入失敗")
            return original_update(queryset, **values)

        with patch.object(QuerySet, "update", fail_final_update):
            with self.assertRaises(IntegrityError):
                self.client.delete(reverse("api:chapter", args=[self.book.pk, first.pk]))

        self.assertEqual(list(self.book.chapters.values_list("pk", "order")), [
            (first.pk, 1), (second.pk, 2),
        ])

    def test_empty_resource_lists_are_valid_and_do_not_write(self):
        for endpoint, model in (
            ("api:character_order", Character),
            ("api:prop_order", Prop),
            ("api:chapter_order", Chapter),
        ):
            with self.subTest(endpoint=endpoint), CaptureQueriesContext(connection) as queries:
                response = self.reorder(endpoint, [])
                self.assertEqual(response.status_code, 200)
                self.assertEqual(self.table_updates(queries, model), [])

    def test_malformed_order_ids_are_rejected_without_partial_writes(self):
        for value in (True, "²", "9" * 5000, 2**80, 1.0, None, {}):
            with self.subTest(value=type(value).__name__):
                response = self.reorder("api:book_order", [value], book=False)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json()["error"]["code"], "invalid_order")
        self.book.refresh_from_db()
        self.assertEqual(self.book.sort_order, 0)


class ChapterAssignmentInputTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.author = get_user_model().objects.create_user(birth_date="1990-01-01", username="chapter-picks-author")
        cls.book = Book.objects.create(owner=cls.author, title="出場章節")
        # 明確保留 pk=1，確認 JSON true 不會被誤認成第一章；其餘章節也指定主鍵，資料庫配號才不會撞到 1。
        cls.first = Chapter.objects.create(pk=1, book=cls.book, order=1)
        cls.second = Chapter.objects.create(pk=2, book=cls.book, order=2)
        other = Book.objects.create(owner=cls.author, title="其他作品")
        cls.outsider = Chapter.objects.create(pk=3, book=other, order=1)
        cls.character = Character.objects.create(book=cls.book, name="配角", role="main")
        cls.prop = Prop.objects.create(book=cls.book, name="信物")
        cls.lead = Character.objects.create(book=cls.book, name="主角", role="lead")

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.client.force_login(self.author)

    def update_picks(self, endpoint, resource, payload):
        return self.client.patch(
            reverse(endpoint, args=[self.book.pk, resource.pk]),
            json.dumps(payload), content_type="application/json",
        )

    def test_invalid_ids_are_ignored_while_valid_same_book_ids_survive(self):
        for endpoint, resource in (("api:character", self.character), ("api:prop", self.prop)):
            with self.subTest(endpoint=endpoint):
                response = self.update_picks(endpoint, resource, {"chapter_ids": [
                    True, False, "²", "9" * 5000, 2**80, None, {}, [], 1.0,
                    self.outsider.pk, str(self.second.pk), self.second.pk,
                ]})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["chapter_ids"], [self.second.pk])
                self.assertEqual(list(resource.chapters.values_list("pk", flat=True)), [self.second.pk])

    def test_decimal_unicode_ids_still_work(self):
        fullwidth_id = str(self.second.pk).translate(str.maketrans("0123456789", "０１２３４５６７８９"))
        for endpoint, resource in (("api:character", self.character), ("api:prop", self.prop)):
            with self.subTest(endpoint=endpoint):
                response = self.update_picks(endpoint, resource, {"chapter_ids": [fullwidth_id]})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["chapter_ids"], [self.second.pk])

    def test_missing_or_non_list_picks_preserve_existing_assignments(self):
        for endpoint, resource in (("api:character", self.character), ("api:prop", self.prop)):
            resource.chapters.set([self.first])
            for payload in ({}, {"chapter_ids": None}, {"chapter_ids": str(self.second.pk)}):
                with self.subTest(endpoint=endpoint, payload=payload):
                    response = self.update_picks(endpoint, resource, payload)
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.json()["chapter_ids"], [self.first.pk])

    def test_an_empty_list_clears_existing_assignments(self):
        for endpoint, resource in (("api:character", self.character), ("api:prop", self.prop)):
            resource.chapters.set([self.first])
            with self.subTest(endpoint=endpoint):
                response = self.update_picks(endpoint, resource, {"chapter_ids": []})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["chapter_ids"], [])
                self.assertFalse(resource.chapters.exists())

    def test_lead_ignores_even_malformed_chapter_picks(self):
        response = self.update_picks("api:character", self.lead, {
            "chapter_ids": [self.first.pk, "²", True],
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["chapter_ids"], [])
        self.assertFalse(self.lead.chapters.exists())


class BookSettingInputTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.author = get_user_model().objects.create_user(birth_date="1990-01-01", username="book-setting-author")
        # 可選項的 pk=1 可揭露 true 被誤認成 ID 的回歸；其餘選項也指定主鍵，資料庫配號才不會撞到 1。
        cls.genre = Genre.objects.create(pk=1, name="可選分類")
        cls.model = LlmModel.objects.create(pk=1, name="可選模型", openrouter_id="test/active")
        cls.current_genre = Genre.objects.create(pk=2, name="既有分類", is_active=False)
        cls.current_model = LlmModel.objects.create(pk=2, name="既有模型", openrouter_id="test/current")
        cls.disabled_genre = Genre.objects.create(pk=3, name="其他停用分類", is_active=False)
        cls.disabled_model = LlmModel.objects.create(
            pk=3, name="停用模型", openrouter_id="test/disabled", is_active=False,
        )
        cls.book = Book.objects.create(
            owner=cls.author, title="設定輸入", genre=cls.current_genre,
            default_model=cls.current_model,
        )

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.client.force_login(self.author)

    def update_setting(self, field, value):
        response = self.client.patch(
            reverse("api:book", args=[self.book.pk]),
            json.dumps({field: value}), content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.book.refresh_from_db()
        return getattr(self.book, field)

    def test_invalid_and_disabled_ids_leave_existing_settings_untouched(self):
        for field, current, disabled in (
            ("genre_id", self.current_genre, self.disabled_genre),
            ("default_model_id", self.current_model, self.disabled_model),
        ):
            for value in (True, False, "²", "9" * 5000, 2**80, {}, [], 1.0, 999999, disabled.pk):
                with self.subTest(field=field, value=type(value).__name__):
                    self.assertEqual(self.update_setting(field, value), current.pk)
        for value in (None, ""):
            with self.subTest(field="default_model_id", value=value):
                self.assertEqual(self.update_setting("default_model_id", value), self.current_model.pk)

    def test_valid_integer_and_decimal_string_ids_select_active_options(self):
        for field, target in (("genre_id", self.genre), ("default_model_id", self.model)):
            for value in (target.pk, str(target.pk), "１"):
                with self.subTest(field=field, value=value):
                    self.assertEqual(self.update_setting(field, value), target.pk)

    def test_empty_or_null_genre_clears_existing_classification(self):
        for value in (None, ""):
            with self.subTest(value=value):
                Book.objects.filter(pk=self.book.pk).update(genre=self.current_genre)
                self.assertIsNone(self.update_setting("genre_id", value))

    def test_existing_disabled_genre_is_preserved_when_submitted_again(self):
        self.assertEqual(
            self.update_setting("genre_id", str(self.current_genre.pk)), self.current_genre.pk,
        )
