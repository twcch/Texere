"""作者版本：覆寫前稿、還原 CAS、權限及生成失敗都不能破壞正文。"""
import json
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import DatabaseError, connection
from django.http import Http404
from django.test import RequestFactory, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core.models import SiteConfiguration
from core.testing import keep_database_connection
from core.texts import site_text

from .api import generations
from .endpoints.chapters import _update_chapter
from .models import Book, Chapter, Genre, LlmModel
from .revision_models import ChapterRevision
from .revisions import (
    RevisionStorageError,
    chapter_version_token,
    content_version,
    restore_revision,
    save_revision,
)
from .testing import publish_chapters
from .utils import reset_stale_generating


class ChapterRevisionTests(TestCase):
    def setUp(self):
        self.enterContext(keep_database_connection())
        cache.clear()
        self.addCleanup(cache.clear)
        self.author = get_user_model().objects.create_user(
            username="revision-author", birth_date="1990-01-01", credits=1000,
        )
        self.other = get_user_model().objects.create_user(username="revision-other", birth_date="1990-01-01")
        self.model = LlmModel.objects.create(name="版本模型", openrouter_id="test/revision", rate_per_kchars=10)
        self.book = Book.objects.create(owner=self.author, title="版本作品", default_model=self.model, is_public=True)
        self.chapter = Chapter.objects.create(
            book=self.book, order=1, title="原章名", content="不應外洩的歷史原稿", word_count=9,
            status=Chapter.Status.DONE, model_used=self.model,
        )
        self.client.force_login(self.author)
        self.revision = save_revision(self.chapter, ChapterRevision.Source.MANUAL)
        self.patch_url = reverse("api:chapter", args=[self.book.pk, self.chapter.pk])
        self.list_url = reverse("api:chapter_revisions", args=[self.book.pk, self.chapter.pk])
        self.detail_url = reverse("api:chapter_revision", args=[self.book.pk, self.chapter.pk, self.revision.pk])
        self.restore_url = reverse("api:chapter_revision_restore", args=[self.book.pk, self.chapter.pk, self.revision.pk])

    def edit(self, content, **extra):
        return self.client.patch(self.patch_url, data=json.dumps({"content": content, **extra}), content_type="application/json")

    def restore(self, token):
        return self.client.post(self.restore_url, data=json.dumps({"expected_version": token}), content_type="application/json")

    def test_sync_only_transfers_changed_manuscript_and_never_writes(self):
        url = reverse("api:chapter_sync", args=[self.book.pk, self.chapter.pk])
        page = self.client.get(reverse("books:studio_chapter", args=[self.book.pk, self.chapter.pk]))
        cfg = page.context["studio_cfg"]
        self.assertEqual(cfg["urls"]["sync"], url)
        known = {"X-Content-Version": cfg["contentVersion"], "X-Title-Version": cfg["fieldVersions"]["chapter"]["title"]}
        response = self.client.get(url, headers=known)
        self.assertEqual(response.json(), {"unchanged": True})
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(self.edit(self.chapter.content, title="另一個裝置的章名").status_code, 200)
        updated = self.client.get(url, headers=known).json()
        self.assertEqual(updated["title"], "另一個裝置的章名")
        self.assertNotEqual(updated["title_version"], known["X-Title-Version"])
        self.assertEqual(updated["content_version"], known["X-Content-Version"])
        self.assertNotIn("prompt", updated)
        known["X-Title-Version"] = updated["title_version"]
        self.assertEqual(self.client.get(url, headers=known).json(), {"unchanged": True})
        self.edit("另一個裝置的內文", expected_content_version=updated["content_version"])
        count = self.chapter.revisions.count()
        manuscript = self.client.get(url, headers=known).json()
        self.assertEqual(manuscript["content"], "另一個裝置的內文")
        self.assertNotEqual(manuscript["content_version"], known["X-Content-Version"])
        self.assertEqual(self.chapter.revisions.count(), count)
        self.assertEqual(self.client.post(url).status_code, 405)

    def test_version_queries_do_not_load_prompts_or_published_manuscripts(self):
        publish_chapters(self.chapter)
        sync = reverse("api:chapter_sync", args=[self.book.pk, self.chapter.pk])
        for url in (sync, self.list_url, self.detail_url):
            with CaptureQueriesContext(connection) as queries:
                response = self.client.get(url)
            self.assertEqual(response.status_code, 200, url)
            if url == sync:
                self.assertFalse(response.json()["has_unpublished_changes"])
                self.assertEqual(response.json()["model"], self.model.name)
            reads = [q["sql"] for q in queries if 'FROM "books_chapter"' in q["sql"]]
            self.assertEqual(len(reads), 1)
            self.assertNotIn('"global_prompt"', reads[0])
            self.assertNotIn('"prompt"', reads[0])
            self.assertNotIn('"published_content"', reads[0].split("CASE")[0])
            self.assertFalse(any('FROM "books_llmmodel"' in q["sql"] for q in queries))

    def test_sync_skips_generation_and_does_not_disclose_drafts_to_readers(self):
        url = reverse("api:chapter_sync", args=[self.book.pk, self.chapter.pk])
        Chapter.objects.filter(pk=self.chapter.pk).update(status=Chapter.Status.GENERATING)
        self.assertEqual(self.client.get(url).json(), {"busy": True})
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_stale_manuscript_needs_explicit_resolution_and_does_not_create_history(self):
        page = self.client.get(reverse("books:studio_chapter", args=[self.book.pk, self.chapter.pk]))
        version = page.context["studio_cfg"]["contentVersion"]
        self.assertEqual(version, content_version(self.chapter))
        response = self.edit("新分頁稿件", expected_content_version=version)
        current = response["X-Content-Version"]
        self.assertNotEqual(current, version)
        count = self.chapter.revisions.count()
        conflict = self.edit("另一份本機稿件", expected_content_version=version)
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.json()["error"]["current_version"], current)
        self.assertEqual(conflict.json()["error"]["current_content"], "新分頁稿件")
        self.assertEqual(self.chapter.revisions.count(), count)
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.content, "新分頁稿件")
        # 第一次其實成功但回應斷線時，重送同稿不誤報衝突或新增版本。
        retry = self.edit("新分頁稿件", expected_content_version=version)
        self.assertEqual(retry["X-Content-Version"], current)
        self.assertEqual(self.chapter.revisions.count(), count)
        resolved = self.edit("另一份本機稿件", expected_content_version=current)
        self.assertEqual(resolved.status_code, 200)
        self.assertNotEqual(resolved["X-Content-Version"], current)

    def test_guard_allows_other_fields_and_handles_generated_draft_without_token(self):
        version = content_version(self.chapter)
        self.client.patch(self.patch_url, {"title": "新章名"}, content_type="application/json")
        saved = self.edit("只調整稿件", expected_content_version=version)
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.json()["title"], "新章名")
        self.assertEqual(self.edit("新內容", expected_content="舊稿").status_code, 409)
        self.assertEqual(self.edit("新內容", expected_content="只調整稿件").status_code, 200)
        data = self.client.get(self.detail_url).json()
        self.assertEqual(data["current"], {"title": "新章名", "content": "新內容"})
        self.assertEqual(data["revision"]["content"], "不應外洩的歷史原稿")
        self.client.force_login(self.other)
        self.assertEqual(self.edit("外人", expected_content_version=version).status_code, 404)

    def test_manual_overwrite_saves_previous_and_current_and_preserves_patch_contract(self):
        response = self.edit("人工新稿", title="新章名")
        self.assertEqual(response.status_code, 200)
        # 新增的發布狀態欄位只增不改，既有四個欄位維持原意。
        self.assertEqual(
            set(response.json()), {"id", "title", "word_count", "status", "published_at", "has_unpublished_changes"},
        )
        snapshots = list(self.chapter.revisions.values_list("title", "content"))
        self.assertIn(("原章名", "不應外洩的歷史原稿"), snapshots)
        self.assertIn(("新章名", "人工新稿"), snapshots)

    def test_restore_saves_the_displaced_draft_and_restores_version_fields(self):
        self.edit("還原前不能丟的稿", title="目前章名")
        self.chapter.refresh_from_db()
        self.chapter.revisions.exclude(pk=self.revision.pk).delete()
        response = self.restore(chapter_version_token(self.chapter))
        self.assertEqual(response.status_code, 200)
        self.chapter.refresh_from_db()
        self.assertEqual((self.chapter.title, self.chapter.content, self.chapter.status, self.chapter.model_used_id),
                         ("原章名", "不應外洩的歷史原稿", Chapter.Status.DONE, self.model.pk))
        self.assertTrue(self.chapter.revisions.filter(content="還原前不能丟的稿", source=ChapterRevision.Source.RESTORE).exists())

    def test_stale_preview_conflicts_without_overwriting_the_other_tabs_new_body(self):
        token = self.client.get(self.detail_url).json()["current_version"]
        self.edit("另一分頁的新稿")
        response = self.restore(token)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error"]["code"], "revision_conflict")
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.content, "另一分頁的新稿")

    def test_generating_chapter_cannot_be_restored_or_manually_overwritten(self):
        Chapter.objects.filter(pk=self.chapter.pk).update(status=Chapter.Status.GENERATING)
        self.chapter.refresh_from_db()
        self.assertEqual(self.restore(chapter_version_token(self.chapter)).status_code, 409)
        self.assertEqual(self.edit("不得寫入").status_code, 409)
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.content, "不應外洩的歷史原稿")

    def test_other_author_receives_404_for_list_preview_and_restore(self):
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(self.list_url).status_code, 404)
        self.assertEqual(self.client.get(self.detail_url).status_code, 404)
        self.assertEqual(self.restore(chapter_version_token(self.chapter)).status_code, 404)

    def test_restricted_genre_also_blocks_its_underage_author(self):
        genre = Genre.objects.create(name="版本年齡限制", is_age_restricted=True)
        self.book.genre = genre
        self.book.save(update_fields=["genre"])
        self.author.birth_date = "2015-01-01"
        self.author.save(update_fields=["birth_date"])
        self.assertEqual(self.client.get(self.list_url).status_code, 403)
        self.assertEqual(self.client.get(self.detail_url).status_code, 403)
        self.assertEqual(self.restore(chapter_version_token(self.chapter)).status_code, 403)

    def test_history_body_is_only_in_owner_preview_and_never_in_reader_or_list(self):
        self.edit("目前公開正文")
        publish_chapters(Chapter.objects.filter(pk=self.chapter.pk))
        self.assertNotIn("content", self.client.get(self.list_url).json()["revisions"][0])
        self.assertEqual(self.client.get(self.detail_url).json()["revision"]["content"], "不應外洩的歷史原稿")
        self.client.logout()
        response = self.client.get(reverse("books:reader", args=[self.book.pk]))
        self.assertContains(response, "目前公開正文")
        self.assertNotContains(response, "不應外洩的歷史原稿")

    def test_the_list_does_not_load_the_text_of_every_revision(self):
        self.edit("目前正文")
        with CaptureQueriesContext(connection) as queries:
            self.assertEqual(self.client.get(self.list_url).status_code, 200)
        listed = [query["sql"] for query in queries if 'FROM "books_chapterrevision"' in query["sql"]]
        self.assertTrue(listed)
        for sql in listed:
            self.assertNotIn('"books_chapterrevision"."content"', sql)

    def test_duplicate_content_does_not_create_duplicate_snapshots(self):
        for _ in range(3):
            self.edit(self.chapter.content)
        self.assertEqual(self.chapter.revisions.count(), 1)

    def test_only_the_latest_fifty_distinct_snapshots_are_retained(self):
        for index in range(52):
            self.chapter.content = f"第 {index} 份不同稿"
            save_revision(self.chapter, ChapterRevision.Source.MANUAL)
        self.assertEqual(self.chapter.revisions.count(), 50)
        self.assertFalse(self.chapter.revisions.filter(content="第 0 份不同稿").exists())
        self.assertTrue(self.chapter.revisions.filter(content="第 51 份不同稿").exists())

    def test_revision_storage_failure_rolls_back_the_entire_manual_edit(self):
        with patch("books.revisions.ChapterRevision.objects.get_or_create", side_effect=DatabaseError("storage")):
            response = self.edit("不能提交的新正文", title="不能提交的章名")
        self.assertEqual(response.status_code, 503)
        self.chapter.refresh_from_db()
        self.assertEqual((self.chapter.title, self.chapter.content), ("原章名", "不應外洩的歷史原稿"))

    def test_failure_after_body_update_rolls_back_both_body_and_previous_snapshot(self):
        create = ChapterRevision.objects.get_or_create
        attempts = 0
        def failing_second(*args, **kwargs):
            nonlocal attempts
            attempts += 1
            if attempts == 2:
                raise DatabaseError("second snapshot")
            return create(*args, **kwargs)
        with patch("books.revisions.ChapterRevision.objects.get_or_create", side_effect=failing_second):
            response = self.edit("不得提交的正文")
        self.assertEqual(response.status_code, 503)
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.content, "不應外洩的歷史原稿")
        self.assertFalse(self.chapter.revisions.filter(content="不得提交的正文").exists())

    def test_restore_storage_failure_keeps_current_content(self):
        self.edit("要保護的現稿")
        self.chapter.refresh_from_db()
        with patch("books.revisions.ChapterRevision.objects.get_or_create", side_effect=DatabaseError("storage")):
            response = self.restore(chapter_version_token(self.chapter))
        self.assertEqual(response.status_code, 503)
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.content, "要保護的現稿")

    def test_deleted_chapter_cannot_be_resurrected_by_stale_patch_or_restore(self):
        token, chapter_id, revision_id = chapter_version_token(self.chapter), self.chapter.pk, self.revision.pk
        Chapter.objects.filter(pk=chapter_id).delete()
        request = RequestFactory().patch("/", data='{"title":"復活"}', content_type="application/json")
        request.user = self.author
        with self.assertRaises(Http404):
            _update_chapter(request, self.chapter)
        with self.assertRaises(Http404):
            restore_revision(chapter_id, revision_id, token)
        self.assertFalse(Chapter.objects.filter(pk=chapter_id).exists())

    def start_generation(self):
        config = SiteConfiguration.get()
        config.openrouter_api_key = "test-key"
        config.save()
        request = RequestFactory().post("/", data="{}", content_type="application/json")
        request.user = self.author
        return generations(request, self.book.pk, self.chapter.pk)

    def generate(self, stream):
        with patch("books.services.stream_chat", return_value=stream):
            response = self.start_generation()
            events = [json.loads(chunk.decode().removeprefix("data: ")) for chunk in response.streaming_content]
            response.close()
        return events

    def expire_claim(self):
        Chapter.objects.filter(pk=self.chapter.pk).update(updated_at=timezone.now() - timedelta(minutes=11))
        self.assertEqual(reset_stale_generating(self.book), 1)
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.generation_token, "")

    # 只驗單次模型呼叫；mock 回應很短，關掉未達字數續寫（另見 books.test_generation_continuation）。
    @patch("books.application.generation.writing.CONTINUATION_MAX_ROUNDS", 0)
    def test_timed_out_old_stream_cannot_overwrite_the_new_claim_with_the_same_original(self):
        with patch("books.services.stream_chat", side_effect=[iter(["A 的前段", "A 的後段"]), iter(["B 的前段", "B 的後段"])]):
            first = self.start_generation()
            first_events = iter(first.streaming_content)
            next(first_events)
            self.expire_claim()
            second = self.start_generation()
            second_events = iter(second.streaming_content)
            next(second_events)
            self.chapter.refresh_from_db()
            new_token = self.chapter.generation_token
            events = [json.loads(chunk.decode().removeprefix("data: ")) for chunk in first_events]
            self.assertIn("error", events[-1])
            self.chapter.refresh_from_db()
            self.assertEqual((self.chapter.generation_token, self.chapter.status, self.chapter.content),
                             (new_token, Chapter.Status.GENERATING, "不應外洩的歷史原稿"))
            list(second_events)
            first.close()
            second.close()
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.content, "B 的前段B 的後段")
        self.assertEqual(self.chapter.generation_token, "")

    def test_abandoning_an_unconsumed_old_response_cannot_release_the_new_claim(self):
        first = self.start_generation()
        self.expire_claim()
        with patch("books.services.stream_chat", return_value=iter(["新的生成稿"])):
            second = self.start_generation()
            second_events = iter(second.streaming_content)
            next(second_events)
            self.chapter.refresh_from_db()
            new_token = self.chapter.generation_token
            first.close()
            self.chapter.refresh_from_db()
            self.assertEqual((self.chapter.status, self.chapter.generation_token), (Chapter.Status.GENERATING, new_token))
            list(second_events)
            second.close()
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.content, "新的生成稿")

    # 只驗單次模型呼叫；mock 回應很短，關掉未達字數續寫（另見 books.test_generation_continuation）。
    @patch("books.application.generation.writing.CONTINUATION_MAX_ROUNDS", 0)
    def test_old_failed_stream_recovery_cannot_clear_the_new_claim(self):
        def broken():
            yield "舊的片段"
            raise RuntimeError("old failure")
        with patch("books.services.stream_chat", side_effect=[broken(), iter(["新稿"])]):
            first = self.start_generation()
            first_events = iter(first.streaming_content)
            next(first_events)
            self.expire_claim()
            second = self.start_generation()
            second_events = iter(second.streaming_content)
            next(second_events)
            self.chapter.refresh_from_db()
            new_token = self.chapter.generation_token
            list(first_events)
            self.chapter.refresh_from_db()
            self.assertEqual((self.chapter.status, self.chapter.generation_token), (Chapter.Status.GENERATING, new_token))
            list(second_events)
            first.close()
            second.close()
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.content, "新稿")

    def test_editing_title_or_prompt_while_generating_keeps_the_independent_claim(self):
        with patch("books.services.stream_chat", return_value=iter(["合法完成稿"])):
            response = self.start_generation()
            events = iter(response.streaming_content)
            next(events)
            update = self.client.patch(self.patch_url, data=json.dumps({"title": "生成中的新章名", "prompt": "下一次提示"}), content_type="application/json")
            self.assertEqual(update.status_code, 200)
            remaining = [json.loads(chunk.decode().removeprefix("data: ")) for chunk in events]
            self.assertTrue(remaining[-1]["done"])
            response.close()
        self.chapter.refresh_from_db()
        self.assertEqual((self.chapter.title, self.chapter.content), ("生成中的新章名", "合法完成稿"))

    def test_completed_ai_rewrite_preserves_the_previous_body_and_records_new_body(self):
        events = self.generate(iter(["AI 完成的新稿"]))
        self.assertTrue(events[-1]["done"])
        self.assertTrue(self.chapter.revisions.filter(content="不應外洩的歷史原稿").exists())
        self.assertTrue(self.chapter.revisions.filter(content="AI 完成的新稿", source=ChapterRevision.Source.AI).exists())

    def test_ai_claim_version_failure_keeps_original_and_does_not_reserve_credits(self):
        with patch("books.application.generation.claim.save_revision", side_effect=RevisionStorageError):
            response = self.start_generation()
        self.assertEqual(response.status_code, 503)
        self.chapter.refresh_from_db()
        self.author.refresh_from_db()
        self.assertEqual((self.chapter.content, self.chapter.status, self.chapter.generation_token),
                         ("不應外洩的歷史原稿", Chapter.Status.DONE, ""))
        self.assertEqual(self.author.credits, 1000)

    def test_completed_ai_version_failure_reports_error_and_rolls_back_new_body(self):
        with patch("books.revisions.save_revision", side_effect=RevisionStorageError):
            events = self.generate(iter(["版本存不下的新稿"]))
        self.assertIn("error", events[-1])
        self.chapter.refresh_from_db()
        self.author.refresh_from_db()
        self.assertEqual((self.chapter.content, self.chapter.status, self.chapter.generation_token),
                         ("不應外洩的歷史原稿", Chapter.Status.DONE, ""))
        self.assertEqual(self.author.credits, 1000)
        self.assertFalse(self.chapter.revisions.filter(content="版本存不下的新稿").exists())

    def test_a_first_generation_that_cannot_be_versioned_gives_the_reason_once(self):
        """片段也存不進版本時，保留草稿的說明與失敗原因是同一句，不重複顯示兩遍。"""
        Chapter.objects.filter(pk=self.chapter.pk).update(content="", word_count=0, status=Chapter.Status.DRAFT)
        with patch("books.revisions.save_revision", side_effect=RevisionStorageError), \
                self.assertLogs("books.application.generation", "ERROR"):
            events = self.generate(iter(["版本存不下的新稿"]))
        self.assertEqual(events[-1]["error"], site_text("revision.failed"))

    def test_failed_ai_rewrite_retains_the_original_and_its_version_without_partial_overwrite(self):
        def broken():
            yield "不應覆寫的片段"
            raise RuntimeError("provider failed")
        events = self.generate(broken())
        self.assertIn("error", events[-1])
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.content, "不應外洩的歷史原稿")
        self.assertFalse(self.chapter.revisions.filter(content="不應覆寫的片段").exists())
        self.assertTrue(self.chapter.revisions.filter(content=self.chapter.content).exists())

    def test_failed_first_generation_records_retained_partial_as_draft(self):
        self.chapter.content = ""
        self.chapter.status = Chapter.Status.DRAFT
        self.chapter.save(update_fields=["content", "status"])
        def broken():
            yield "可繼續編輯的片段"
            raise RuntimeError("provider failed")
        self.generate(broken())
        self.chapter.refresh_from_db()
        self.assertEqual((self.chapter.content, self.chapter.status), ("可繼續編輯的片段", Chapter.Status.DRAFT))
        self.assertTrue(self.chapter.revisions.filter(content=self.chapter.content, source=ChapterRevision.Source.AI_PARTIAL).exists())


class ChapterRevisionSessionTests(TestCase):
    """同一分頁的連續手動修改合併成一筆版本，AI 原稿與其他來源不會被擠掉或覆寫。"""

    S1 = "11111111-1111-4111-8111-000000000001"
    S2 = "22222222-2222-4222-8222-000000000002"

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.author = get_user_model().objects.create_user(username="session-author", birth_date="1990-01-01")
        self.model = LlmModel.objects.create(name="工作階段模型", openrouter_id="test/session", rate_per_kchars=10)
        self.book = Book.objects.create(owner=self.author, title="工作階段作品", default_model=self.model)
        self.chapter = Chapter.objects.create(
            book=self.book, order=1, title="第一章", content="AI 生成的原稿", word_count=7,
            status=Chapter.Status.DONE, model_used=self.model,
        )
        self.ai = save_revision(self.chapter, ChapterRevision.Source.AI)
        self.url = reverse("api:chapter", args=[self.book.pk, self.chapter.pk])
        self.client.force_login(self.author)

    def edit(self, content, session=None, **extra):
        payload = {"content": content, **extra}
        if session is not None:
            payload["edit_session"] = session
        return self.client.patch(self.url, data=json.dumps(payload), content_type="application/json")

    def bodies(self):
        return list(self.chapter.revisions.order_by("created_at", "pk").values_list("content", flat=True))

    def test_same_tab_autosaves_within_ten_minutes_update_one_manual_revision(self):
        for text in ("第一次修改", "第二次修改", "第三次修改"):
            self.assertEqual(self.edit(text, self.S1).status_code, 200)
        self.assertEqual(self.bodies(), ["AI 生成的原稿", "第三次修改"])
        tip = self.chapter.revisions.get(content="第三次修改")
        self.assertEqual((tip.source, tip.edit_session), (ChapterRevision.Source.MANUAL, self.S1))

    def test_ai_original_survives_long_sessions_that_would_exceed_the_cap(self):
        for index in range(60):
            self.assertEqual(self.edit(f"連續修稿第 {index} 次", self.S1).status_code, 200)
        self.ai.refresh_from_db()
        self.assertEqual(self.ai.content, "AI 生成的原稿")
        self.assertEqual(self.chapter.revisions.count(), 2)

    def test_legacy_pre_edit_snapshot_is_never_merged(self):
        legacy = Chapter.objects.create(
            book=self.book, order=2, title="舊章", content="沒有版本紀錄的舊稿", word_count=8,
            status=Chapter.Status.DONE,
        )
        url = reverse("api:chapter", args=[self.book.pk, legacy.pk])
        for text in ("舊章修改一", "舊章修改二"):
            self.client.patch(url, data=json.dumps({"content": text, "edit_session": self.S1}),
                              content_type="application/json")
        self.assertEqual(
            list(legacy.revisions.order_by("created_at", "pk").values_list("content", "edit_session")),
            [("沒有版本紀錄的舊稿", ""), ("舊章修改二", self.S1)],
        )

    def test_saves_without_a_valid_session_keep_one_revision_per_body(self):
        self.edit("沒有工作階段一")
        self.edit("沒有工作階段二", "not-a-uuid")
        self.assertEqual(self.bodies(), ["AI 生成的原稿", "沒有工作階段一", "沒有工作階段二"])

    def test_another_tabs_session_never_overwrites_the_previous_sessions_revision(self):
        self.edit("甲分頁修改", self.S1)
        self.edit("乙分頁修改", self.S2)
        self.edit("甲分頁再修改", self.S1)
        self.assertEqual(self.bodies(), ["AI 生成的原稿", "甲分頁修改", "乙分頁修改", "甲分頁再修改"])

    def test_window_expiry_starts_a_new_revision(self):
        self.edit("十分鐘前的修改", self.S1)
        self.chapter.revisions.filter(edit_session=self.S1).update(
            coalesce_until=timezone.now() - timedelta(seconds=1),
        )
        self.edit("新的檢查點", self.S1)
        self.assertEqual(self.bodies(), ["AI 生成的原稿", "十分鐘前的修改", "新的檢查點"])

    def test_returning_to_an_existing_snapshot_merges_nothing_and_succeeds(self):
        self.edit("暫時的修改", self.S1)
        response = self.edit("AI 生成的原稿", self.S1)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.bodies(), ["AI 生成的原稿", "暫時的修改"])

    def test_restoring_closes_the_manual_session(self):
        self.edit("還原前的修改", self.S1)
        self.chapter.refresh_from_db()
        restore_revision(self.chapter.pk, self.ai.pk, chapter_version_token(self.chapter))
        self.edit("還原後的修改", self.S1)
        self.assertIn("還原前的修改", self.bodies())
        self.assertIn("還原後的修改", self.bodies())

    def test_preview_token_is_rejected_after_a_coalesced_autosave(self):
        self.edit("第一次", self.S1)
        self.chapter.refresh_from_db()
        token = chapter_version_token(self.chapter)
        self.edit("第二次", self.S1)
        restore_url = reverse("api:chapter_revision_restore", args=[self.book.pk, self.chapter.pk, self.ai.pk])
        response = self.client.post(restore_url, data=json.dumps({"expected_version": token}),
                                    content_type="application/json")
        self.assertEqual(response.status_code, 409)
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.content, "第二次")

    def test_merge_storage_failure_rolls_back_the_whole_edit(self):
        self.edit("已保存的修改", self.S1)
        with patch("books.revisions._merge_into_session", side_effect=DatabaseError("revision write failed")):
            response = self.edit("不能半套保存", self.S1)
        self.assertEqual(response.status_code, 503)
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.content, "已保存的修改")
        self.assertEqual(self.bodies(), ["AI 生成的原稿", "已保存的修改"])

    def test_rows_inserted_without_session_columns_still_save_after_an_automatic_rollback(self):
        """部署健康檢查失敗會切回舊版程式；舊程式的 INSERT 不含新欄位，資料庫預設值要讓它照常寫入。"""
        now = timezone.now()
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO books_chapterrevision (chapter_id, title, content, status, word_count, source,"
                " chapter_updated_at, created_at, fingerprint) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                [self.chapter.pk, "第一章", "舊程式寫的版本", Chapter.Status.DONE, 7,
                 ChapterRevision.Source.MANUAL, now, now, "f" * 64],
            )
        legacy = self.chapter.revisions.get(content="舊程式寫的版本")
        self.assertEqual((legacy.edit_session, legacy.coalesce_until), ("", None))
        self.assertEqual(self.edit("新程式接著修改", self.S1).status_code, 200)
        legacy.refresh_from_db()
        self.assertEqual(legacy.content, "舊程式寫的版本", "rows without a session are never merged")
