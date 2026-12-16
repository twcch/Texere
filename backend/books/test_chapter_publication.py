"""發布是明確動作；草稿、生成、版本還原與公開快照互不覆蓋。"""
import json
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import DatabaseError, connection
from django.db.migrations.executor import MigrationExecutor
from django.test import Client, TestCase, TransactionTestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core.seo_crawling import _section_items
from core.seo_policy import public_books, public_chapters

from .chapter_publication import (
    PUBLISHED_METADATA_FIELDS,
    PublicationError,
    as_published_chapter,
    draft_publication_token,
    publish_chapter,
)
from .models import Book, Chapter, Genre, LlmModel
from .reader_models import BookBookmark, ReadingProgress
from .revision_models import ChapterRevision
from .revisions import (
    chapter_version_token,
    restore_revision,
    save_revision,
    write_generated_chapter,
)


class ChapterPublicationTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.author = get_user_model().objects.create_user(
            username="publication-author", birth_date="1990-01-01", credits=300,
        )
        self.reader = get_user_model().objects.create_user(username="publication-reader", birth_date="1990-01-01")
        self.model = LlmModel.objects.create(name="發布模型", openrouter_id="test/publication")
        self.book = Book.objects.create(owner=self.author, title="明確發布作品", is_public=True)
        self.chapter = Chapter.objects.create(
            book=self.book, title="草稿章名", content="草稿正文，不可自動對外。", word_count=12,
            model_used=self.model, status=Chapter.Status.DONE,
        )
        self.url = reverse("api:chapter_publication", args=[self.book.pk, self.chapter.pk])
        self.client.force_login(self.author)

    def publish(self, chapter=None, token=None):
        chapter = chapter or self.chapter
        result = publish_chapter(
            user=self.author, book_id=chapter.book_id, chapter_id=chapter.pk,
            expected_token=token or draft_publication_token(chapter),
        )
        chapter.refresh_from_db()
        return result

    def post(self, token):
        return self.client.post(self.url, json.dumps({"expected_token": token}), content_type="application/json")

    def test_done_draft_requires_explicit_publication_and_preview_is_owner_only(self):
        self.assertIsNone(self.chapter.published_at)
        self.assertIsNone(as_published_chapter(self.chapter))
        self.assertFalse(self.book.published_chapters().exists())
        preview = self.client.get(self.url)
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(preview.json()["chapter"]["content"], self.chapter.content)
        self.assertTrue(preview.json()["can_publish"])
        self.assertIsNone(preview.json()["chapter"]["published_at"])
        self.assertEqual(len(preview.json()["expected_token"]), 64)
        self.client.force_login(self.reader)
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertEqual(self.post(draft_publication_token(self.chapter)).status_code, 404)
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)

    def test_publish_preserves_draft_time_balances_and_versions_and_replay_is_unchanged(self):
        token = draft_publication_token(self.chapter)
        before = self.chapter.updated_at
        response = self.post(token)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["unchanged"])
        self.chapter.refresh_from_db()
        first_time = self.chapter.published_at
        self.assertEqual(self.chapter.updated_at, before)
        self.assertEqual(self.chapter.published_content, self.chapter.content)
        self.assertEqual(self.chapter.published_model_used_id, self.model.pk)
        self.assertEqual(self.chapter.revisions.count(), 0)
        self.author.refresh_from_db()
        self.assertEqual(self.author.credits, 300)
        self.assertTrue(self.post(token).json()["unchanged"])
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.published_at, first_time)

    def test_preview_then_changed_draft_conflicts_even_when_update_skips_timestamp(self):
        self.publish()
        preview_token = self.client.get(self.url).json()["expected_token"]
        Chapter.objects.filter(pk=self.chapter.pk).update(title="新草稿章名", content="另一分頁的新正文")
        response = self.post(preview_token)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error"]["code"], "publication_conflict")
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.published_title, "草稿章名")
        self.assertEqual(self.chapter.content, "另一分頁的新正文")

    def test_blank_and_generating_drafts_cannot_publish_or_replace_previous_snapshot(self):
        self.publish()
        original = self.chapter.published_content
        Chapter.objects.filter(pk=self.chapter.pk).update(content=" \n\t", status=Chapter.Status.DRAFT)
        preview = self.client.get(self.url).json()
        self.assertFalse(preview["can_publish"])
        self.assertEqual(self.post(preview["expected_token"]).status_code, 400)
        Chapter.objects.filter(pk=self.chapter.pk).update(status=Chapter.Status.GENERATING)
        preview = self.client.get(self.url).json()
        self.assertFalse(preview["can_publish"])
        self.assertEqual(self.post(preview["expected_token"]).status_code, 409)
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.published_content, original)

    def test_author_age_and_csrf_are_checked_before_preview_or_publish(self):
        genre = Genre.objects.create(name="發布限制級", is_age_restricted=True)
        self.book.genre = genre
        self.book.save(update_fields=["genre"])
        self.author.birth_date = "2015-01-01"
        self.author.save(update_fields=["birth_date"])
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.post(draft_publication_token(self.chapter)).status_code, 403)
        self.book.genre = None
        self.book.save(update_fields=["genre"])
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.author)
        self.assertEqual(client.post(self.url, {"expected_token": draft_publication_token(self.chapter)}).status_code, 403)

    def test_wrong_book_missing_and_malformed_token_never_publish(self):
        other = Book.objects.create(owner=self.author, title="另一作品")
        wrong = reverse("api:chapter_publication", args=[other.pk, self.chapter.pk])
        self.assertEqual(self.client.get(wrong).status_code, 404)
        for token in (None, 1, "x" * 64, "a" * 63):
            self.assertEqual(self.post(token).status_code, 400)
        self.chapter.refresh_from_db()
        self.assertIsNone(self.chapter.published_at)

    def test_manual_edit_generation_and_revision_restore_leave_published_snapshot_unchanged(self):
        self.publish()
        original = self.chapter.published_content
        revision = save_revision(self.chapter, ChapterRevision.Source.MANUAL)
        patch_url = reverse("api:chapter", args=[self.book.pk, self.chapter.pk])
        result = self.client.patch(patch_url, json.dumps({"content": "人工新草稿", "title": "新稿標題"}), content_type="application/json")
        self.assertEqual(result.status_code, 200)
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.published_content, original)
        self.assertEqual(self.chapter.published_title, "草稿章名")
        restore_revision(self.chapter.pk, revision.pk, chapter_version_token(self.chapter))
        self.chapter.refresh_from_db()
        Chapter.objects.filter(pk=self.chapter.pk).update(status=Chapter.Status.GENERATING, generation_token="publication-generation")
        self.chapter.refresh_from_db()
        write_generated_chapter(
            self.chapter, {"content": "生成的新草稿", "word_count": 6, "status": Chapter.Status.DONE},
            ChapterRevision.Source.AI, "publication-generation",
        )
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.content, "生成的新草稿")
        self.assertEqual(self.chapter.published_content, original)

    def test_snapshot_maps_relation_cache_without_mutating_author_instance(self):
        self.publish()
        second = LlmModel.objects.create(name="草稿新模型", openrouter_id="test/new-draft")
        Chapter.objects.filter(pk=self.chapter.pk).update(model_used=second, title="草稿新名", content="新稿正文")
        chapter = Chapter.objects.select_related("model_used", "published_model_used").get(pk=self.chapter.pk)
        with self.assertNumQueries(0):
            snapshot = as_published_chapter(chapter)
            self.assertEqual(snapshot.model_used.pk, self.model.pk)
            self.assertEqual(snapshot.title, "草稿章名")
            self.assertEqual(snapshot.paragraphs, ["草稿正文，不可自動對外。"])
        self.assertEqual((chapter.title, chapter.content, chapter.model_used_id), ("草稿新名", "新稿正文", second.pk))
        self.assertEqual(snapshot.published_content, "")
        with self.assertRaisesMessage(ValueError, "僅供顯示"):
            snapshot.save()

    def test_stale_author_model_save_cannot_revert_another_tabs_new_publication(self):
        stale = Chapter.objects.get(pk=self.chapter.pk)
        self.publish()
        stale.title = "稍後儲存的草稿章名"
        stale.save()
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.title, stale.title)
        self.assertEqual(self.chapter.published_title, "草稿章名")
        self.assertEqual(self.chapter.published_content, "草稿正文，不可自動對外。")
        with self.assertRaisesMessage(ValueError, "發布服務"):
            stale.save(update_fields=["published_at"])

    def test_metadata_snapshot_and_stats_never_read_either_body_and_keep_query_count_fixed(self):
        self.publish()
        Chapter.objects.filter(pk=self.chapter.pk).update(content="未發布的新草稿", word_count=999, status=Chapter.Status.GENERATING)
        for count in (1, 12):
            for number in range(2, count + 1):
                chapter, created = Chapter.objects.get_or_create(book=self.book, order=number, defaults={"content": "更多發布正文", "word_count": 6})
                if created:
                    self.publish(chapter)
            with CaptureQueriesContext(connection) as queries:
                rows = list(self.book.published_chapters().only("pk", "book_id", "order", *PUBLISHED_METADATA_FIELDS))
                snapshots = [as_published_chapter(chapter, include_content=False) for chapter in rows]
                book = Book.objects.with_published_stats().get(pk=self.book.pk)
                self.assertEqual(book.done_count, count)
                self.assertEqual(book.total_words, 12 + 6 * (count - 1))
            self.assertEqual(len(queries), 2, [query["sql"] for query in queries])
            self.assertTrue(all(snapshot.content == "" for snapshot in snapshots))
            self.assertTrue(all('"books_chapter"."content"' not in query["sql"] and '"books_chapter"."published_content"' not in query["sql"] for query in queries))
        author_book = Book.objects.with_chapter_stats().get(pk=self.book.pk)
        self.assertEqual(author_book.done_count, 0)
        with self.assertRaisesMessage(ValueError, "發布快照缺少"):
            as_published_chapter(Chapter.objects.only("pk").get(pk=self.chapter.pk), include_content=False)

    def test_model_deletion_nulls_both_draft_and_publication_without_deleting_chapter(self):
        self.publish()
        self.model.delete()
        self.chapter.refresh_from_db()
        self.assertIsNone(self.chapter.model_used_id)
        self.assertIsNone(self.chapter.published_model_used_id)
        self.assertEqual(as_published_chapter(self.chapter).content, self.chapter.content)

    def test_storage_failure_keeps_published_snapshot_and_draft(self):
        self.publish()
        original = self.chapter.published_content
        Chapter.objects.filter(pk=self.chapter.pk).update(content="等待發布的新稿")
        self.chapter.refresh_from_db()
        with patch("books.models.ChapterQuerySet.update", side_effect=DatabaseError("storage")):
            with self.assertRaises(PublicationError) as caught:
                self.publish()
        self.assertEqual(caught.exception.code, "publication_failed")
        self.chapter.refresh_from_db()
        self.assertEqual((self.chapter.published_content, self.chapter.content), (original, "等待發布的新稿"))

    def test_unpublished_chapters_are_absent_from_catalog_seo_and_reader_interactions(self):
        self.client.logout()
        self.assertFalse(public_books().filter(pk=self.book.pk).exists())
        self.assertFalse(public_chapters().filter(pk=self.chapter.pk).exists())
        for name in ("books:home", "books:shelf"):
            self.assertNotContains(self.client.get(reverse(name)), self.book.title)
        self.assertEqual(self.client.get(reverse("books:book_detail", args=[self.book.pk])).status_code, 404)
        self.client.force_login(self.reader)
        progress = reverse("api:reading_progress", args=[self.book.pk])
        self.assertEqual(self.client.get(progress).status_code, 404)

    def test_reading_metadata_progress_and_seo_keep_old_snapshot_during_regeneration(self):
        self.publish()
        BookBookmark.objects.create(user=self.reader, book=self.book)
        ReadingProgress.objects.create(user=self.reader, book=self.book, chapter=self.chapter, ratio=0.4)
        Chapter.objects.filter(pk=self.chapter.pk).update(
            title="不能外洩的新章名", content="不能外洩的新正文", word_count=800,
            status=Chapter.Status.GENERATING, prior_status=Chapter.Status.DONE,
        )
        self.client.force_login(self.reader)
        for url in (reverse("books:book_detail", args=[self.book.pk]), reverse("books:reading_library")):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200)
            self.assertContains(response, "草稿章名")
            self.assertNotContains(response, "不能外洩")
        self.assertTrue(public_chapters().filter(pk=self.chapter.pk).exists())
        self.assertEqual(self.client.get(reverse("api:reading_progress", args=[self.book.pk])).json()["progress"]["chapterId"], str(self.chapter.pk))


    def test_draft_changes_do_not_create_follow_updates_or_change_sitemap_lastmod(self):
        BookBookmark.objects.create(user=self.reader, book=self.book)
        self.publish()
        original_time = self.chapter.published_at
        Book.objects.filter(pk=self.book.pk).update(updated_at=original_time - timedelta(days=1))
        self.client.force_login(self.reader)
        updates = reverse("books:book_updates")
        self.assertContains(self.client.get(updates), self.book.title)
        self.client.post(reverse("books:mark_update_seen", args=[self.book.pk]))
        Chapter.objects.filter(pk=self.chapter.pk).update(
            title="不可外洩的未發布修訂", content="", status=Chapter.Status.DRAFT,
            word_count=0, updated_at=original_time + timedelta(days=1),
        )
        self.assertNotContains(self.client.get(updates), self.book.title)
        all_updates = self.client.get(updates, {"tab": "all"})
        self.assertContains(all_updates, "草稿章名")
        self.assertNotContains(all_updates, "不可外洩")
        books = _section_items("books")[:10]
        chapters = _section_items("chapters")[:10]
        self.assertEqual((books[0].lastmod, chapters[0].lastmod), (original_time, original_time))
        self.assertTrue(public_chapters().filter(pk=self.chapter.pk).exists())

    def test_reader_shows_only_the_published_snapshot_and_no_second_body_in_context(self):
        public_text = "可見開頭。" * 50 + "發布版中段。" * 100 + "可見結尾。" * 50
        Chapter.objects.filter(pk=self.chapter.pk).update(content=public_text, prompt="不能外洩的創作提示")
        self.chapter.refresh_from_db()
        self.publish()
        Chapter.objects.filter(pk=self.chapter.pk).update(title="草稿祕密章名", content="未發布草稿祕密正文", status=Chapter.Status.GENERATING)
        for user in (None, self.reader, self.author):
            with self.subTest(user=getattr(user, "username", "anonymous")):
                if user:
                    self.client.force_login(user)
                else:
                    self.client.logout()
                response = self.client.get(reverse("books:reader", args=[self.book.pk]))
                self.assertEqual(response.status_code, 200)
                chapter = response.context["chapter"]
                self.assertEqual((chapter.title, chapter.content), ("草稿章名", public_text))
                self.assertEqual(chapter.published_content, "")
                self.assertEqual(chapter.prompt, "")
                self.assertNotContains(response, "草稿祕密")
                self.assertNotContains(response, "不能外洩的創作提示")
                for part in ("可見開頭", "發布版中段", "可見結尾"):
                    self.assertContains(response, part)

    def test_title_word_count_and_model_changes_each_require_a_new_publication(self):
        self.publish()
        for values in ({"title": "改章名"}, {"word_count": 100}, {"model_used_id": None}):
            with self.subTest(values=values):
                previous = self.chapter.published_at
                Chapter.objects.filter(pk=self.chapter.pk).update(**values)
                self.chapter.refresh_from_db()
                result = self.publish()
                self.assertFalse(result.unchanged)
                self.assertGreater(self.chapter.published_at, previous)


class PublicationMigrationTests(TransactionTestCase):
    """使用測試資料庫與歷史模型，實際跨過 schema migration，完全不讀本機 data。"""

    def test_migration_preserves_private_done_and_original_snapshot_while_generation_is_running(self):
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        try:
            executor.migrate([("books", "0019_book_cover_library")])
            old = executor.loader.project_state([("books", "0019_book_cover_library")]).apps
            User = old.get_model("accounts", "User")
            OldBook = old.get_model("books", "Book")
            OldChapter = old.get_model("books", "Chapter")
            OldRevision = old.get_model("books", "ChapterRevision")
            OldModel = old.get_model("books", "LlmModel")
            author = User.objects.create(username="migration-publication-author")
            book = OldBook.objects.create(owner_id=author.pk, title="私人舊稿", is_public=False)
            original_model = OldModel.objects.create(name="舊模型", openrouter_id="test/old")
            claimed_model = OldModel.objects.create(name="新模型", openrouter_id="test/new")
            done = OldChapter.objects.create(book_id=book.pk, order=1, title="舊章", content="舊正文", word_count=3, status="done", model_used_id=original_model.pk)
            generating = OldChapter.objects.create(book_id=book.pk, order=2, title="生成時改過的章名", content="原正文", word_count=3, status="generating", prior_status="done", model_used_id=claimed_model.pk)
            draft = OldChapter.objects.create(book_id=book.pk, order=3, content="未發布草稿", status="draft")
            first_generation = OldChapter.objects.create(book_id=book.pk, order=4, status="generating", prior_status="draft")
            missing_history = OldChapter.objects.create(
                book_id=book.pk, order=5, title="無歷史的原稿", content="保留此正文", word_count=5,
                status="generating", prior_status="done", model_used_id=claimed_model.pk,
            )
            prior_time = timezone.now() - timedelta(days=2)
            OldRevision.objects.create(
                chapter_id=generating.pk, title="原發布章名", content="原正文", word_count=3,
                status="done", source="ai", model_used_id=original_model.pk,
                chapter_updated_at=prior_time, fingerprint="migration-original-publication",
            )
            executor = MigrationExecutor(connection)
            executor.migrate([("books", "0020_chapter_publication_snapshot")])
            updated = executor.loader.project_state([("books", "0020_chapter_publication_snapshot")]).apps.get_model("books", "Chapter")
            inherited = updated.objects.get(pk=done.pk)
            self.assertEqual((inherited.published_title, inherited.published_content, inherited.published_model_used_id), ("舊章", "舊正文", original_model.pk))
            self.assertEqual(inherited.published_at, done.updated_at)
            previous = updated.objects.get(pk=generating.pk)
            self.assertEqual((previous.published_title, previous.published_content, previous.published_model_used_id, previous.published_at), ("原發布章名", "原正文", original_model.pk, prior_time))
            self.assertEqual(previous.model_used_id, claimed_model.pk)
            fallback = updated.objects.get(pk=missing_history.pk)
            self.assertEqual((fallback.published_content, fallback.published_word_count), ("保留此正文", 5))
            self.assertIsNone(fallback.published_model_used_id)
            self.assertFalse(updated.objects.filter(pk__in=[draft.pk, first_generation.pk], published_at__isnull=False).exists())
        finally:
            MigrationExecutor(connection).migrate(latest)


class UnpublishedChangesIndicatorTests(TestCase):
    """工作台即時標示「有未發布的修改」：儲存回應與章節清單都與 draft_matches_publication 一致。"""

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.author = get_user_model().objects.create_user(username="indicator-author", birth_date="1990-01-01")
        self.model = LlmModel.objects.create(name="標示模型", openrouter_id="test/indicator")
        self.book = Book.objects.create(owner=self.author, title="標示作品")
        self.chapter = Chapter.objects.create(
            book=self.book, order=1, title="第一章", content="已發布的正文", word_count=6,
            status=Chapter.Status.DONE, model_used=self.model,
        )
        self.client.force_login(self.author)
        self.patch_url = reverse("api:chapter", args=[self.book.pk, self.chapter.pk])

    def edit(self, **payload):
        return self.client.patch(self.patch_url, data=json.dumps(payload), content_type="application/json").json()

    def test_patch_reports_unpublished_published_and_changed_states(self):
        data = self.edit(content="尚未發布的正文")
        self.assertIsNone(data["published_at"])
        self.assertTrue(data["has_unpublished_changes"])
        publish_chapter(user=self.author, book_id=self.book.pk, chapter_id=self.chapter.pk,
                        expected_token=draft_publication_token(Chapter.objects.get(pk=self.chapter.pk)))
        data = self.edit(content="發布後又修改")
        self.assertIsNotNone(data["published_at"])
        self.assertTrue(data["has_unpublished_changes"])
        data = self.edit(content="尚未發布的正文")
        self.assertFalse(data["has_unpublished_changes"], "改回發布版本的內容就沒有待發布的修改")

    def test_list_annotation_matches_the_python_check_including_null_models(self):
        from .chapter_publication import draft_matches_publication, unpublished_changes_annotation

        other = LlmModel.objects.create(name="另一模型", openrouter_id="test/indicator-other")
        rows = [
            dict(title="手寫已發布", model_used=None, published=dict(model=None)),
            dict(title="AI 已發布", model_used=self.model, published=dict(model=self.model)),
            dict(title="換過模型", model_used=other, published=dict(model=self.model)),
            dict(title="模型已刪", model_used=None, published=dict(model=self.model)),
            dict(title="章名改過", model_used=None, published=dict(model=None, title="舊章名")),
            dict(title="從未發布", model_used=None, published=None),
        ]
        for order, row in enumerate(rows, start=2):
            chapter = Chapter.objects.create(
                book=self.book, order=order, title=row["title"], content="內文", word_count=2,
                status=Chapter.Status.DONE, model_used=row["model_used"],
            )
            if row["published"] is not None:
                Chapter.objects.filter(pk=chapter.pk).update(
                    published_at=timezone.now(), published_title=row["published"].get("title", row["title"]),
                    published_content="內文", published_word_count=2,
                    published_model_used=row["published"]["model"],
                )
        annotated = {c.pk: c.has_unpublished_changes for c in
                     self.book.chapters.annotate(has_unpublished_changes=unpublished_changes_annotation())}
        for chapter in self.book.chapters.all():
            self.assertEqual(annotated[chapter.pk], not draft_matches_publication(chapter), chapter.title)

    def test_studio_marks_chapters_and_toolbar_without_reading_other_bodies(self):
        draft = Chapter.objects.create(book=self.book, order=2, title="空白草稿", status=Chapter.Status.DRAFT)
        publish_chapter(user=self.author, book_id=self.book.pk, chapter_id=self.chapter.pk,
                        expected_token=draft_publication_token(Chapter.objects.get(pk=self.chapter.pk)))
        Chapter.objects.filter(pk=self.chapter.pk).update(content="發布後的新草稿", word_count=7)
        page = self.client.get(reverse("books:studio_chapter", args=[self.book.pk, self.chapter.pk])).content.decode()
        current = page.split(f'data-chapter-item="{self.chapter.pk}"', 1)[1].split("</a>", 1)[0]
        self.assertIn("待發布", current)
        blank = page.split(f'data-chapter-item="{draft.pk}"', 1)[1].split("</a>", 1)[0]
        self.assertRegex(blank, r"data-ch-publication[^>]*hidden")
        self.assertIn('data-publication="changed"', page)

    def test_view_parameter_reopens_the_requested_panel(self):
        draft = Chapter.objects.create(book=self.book, order=2, title="空白草稿", status=Chapter.Status.DRAFT)
        url = reverse("books:studio_chapter", args=[self.book.pk, draft.pk])
        self.assertEqual(self.client.get(url).context["active_view"], "prompt")
        self.assertEqual(self.client.get(url, {"view": "content"}).context["active_view"], "content")
        self.assertEqual(self.client.get(url, {"view": "elsewhere"}).context["active_view"], "prompt")
