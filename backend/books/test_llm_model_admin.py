"""LLM 模型後台可以刪除；刪除只清空引用，不連帶刪掉作品、章節與對話，舊帳名稱也不受影響。"""
from django.contrib import admin
from django.contrib.admin.models import DELETION, LogEntry
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.test import RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import CreditTransaction, User
from audit.models import AiCallLog
from books.testing import publish_chapters
from chat.models import Conversation, Message

from .models import Book, Chapter, Genre, LlmModel
from .revision_models import ChapterRevision


class LlmModelAdminDeletionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.root = User.objects.create_superuser(birth_date="1990-01-01", username="llm-root", password=None)
        cls.keep = LlmModel.objects.create(name="保留的模型", vendor="Test", openrouter_id="test/keep", sort_order=1)
        cls.old = LlmModel.objects.create(name="舊版模型", vendor="Test", openrouter_id="test/old", sort_order=2)
        cls.older = LlmModel.objects.create(name="更舊的模型", vendor="Test", openrouter_id="test/older", sort_order=3)

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.client.force_login(self.root)

    def delete_url(self, model):
        return reverse("admin:books_llmmodel_delete", args=[model.pk])

    def build_content_that_points_at(self, model):
        """作品、章節、版本、對話各有一個外鍵指到這顆模型，另外還有只存名稱的帳。"""
        book = Book.objects.create(owner=self.root, title="用過舊模型的作品", default_model=model, is_public=True)
        chapter = publish_chapters(Chapter.objects.create(
            book=book, order=1, title="第一章", content="既有正文", word_count=4,
            status=Chapter.Status.DONE, model_used=model,
        ))
        revision = ChapterRevision.objects.create(
            chapter=chapter, title="第一章", content="既有正文", status=Chapter.Status.DONE, word_count=4,
            model_used=model, source=ChapterRevision.Source.AI,
            chapter_updated_at=timezone.now(), fingerprint="a" * 64,
        )
        conversation = Conversation.objects.create(owner=self.root, title="討論", model=model)
        message = Message.objects.create(
            conversation=conversation, role=Message.Role.ASSISTANT, content="AI 回覆", model_name=model.name,
        )
        call = AiCallLog.objects.create(
            purpose=AiCallLog.Purpose.CHAT, model_ref=model.openrouter_id, model_name=model.name, model_pk=model.pk,
        )
        ledger = CreditTransaction.objects.create(
            user=self.root, action="生成第 1 章", model_name=model.name, delta=-3,
        )
        return book, chapter, revision, conversation, message, call, ledger

    def test_change_page_offers_delete_and_the_confirmation_page_opens(self):
        change = self.client.get(reverse("admin:books_llmmodel_change", args=[self.old.pk]))
        self.assertContains(change, self.delete_url(self.old))
        confirm = self.client.get(self.delete_url(self.old))
        self.assertEqual(confirm.status_code, 200)
        self.assertContains(confirm, "舊版模型")
        self.assertTrue(LlmModel.objects.filter(pk=self.old.pk).exists())  # 只是確認頁，還沒刪

    def test_confirmed_delete_removes_only_that_model_and_keeps_everything_that_used_it(self):
        book, chapter, revision, conversation, message, call, ledger = self.build_content_that_points_at(self.old)
        untouched = Book.objects.create(owner=self.root, title="用保留模型的作品", default_model=self.keep)

        response = self.client.post(self.delete_url(self.old), {"post": "yes"})

        self.assertRedirects(response, reverse("admin:books_llmmodel_changelist"))
        self.assertFalse(LlmModel.objects.filter(pk=self.old.pk).exists())
        self.assertEqual(
            set(LlmModel.objects.values_list("pk", flat=True)), {self.keep.pk, self.older.pk},
        )
        for obj in (book, chapter, revision, conversation, message, call, ledger, untouched):
            obj.refresh_from_db()  # 全都還在，沒有被連鎖刪除
        self.assertIsNone(book.default_model_id)
        self.assertIsNone(chapter.model_used_id)
        self.assertIsNone(revision.model_used_id)
        self.assertIsNone(conversation.model_id)
        self.assertEqual(untouched.default_model_id, self.keep.pk)
        self.assertEqual(chapter.content, "既有正文")
        self.assertEqual(chapter.status, Chapter.Status.DONE)
        # 舊帳靠名稱快照，不靠外鍵
        self.assertEqual(message.model_name, "舊版模型")
        self.assertEqual(call.model_name, "舊版模型")
        self.assertEqual(ledger.model_name, "舊版模型")

    def test_pages_that_showed_the_deleted_model_still_render(self):
        book, chapter, *_ = self.build_content_that_points_at(self.old)
        self.client.post(self.delete_url(self.old), {"post": "yes"})

        studio = self.client.get(reverse("books:studio_chapter", args=[book.pk, chapter.pk]))
        reader = self.client.get(reverse("books:reader_chapter", args=[book.pk, 1]))

        self.assertEqual(studio.status_code, 200)
        self.assertEqual(reader.status_code, 200)
        self.assertContains(reader, "既有正文")
        self.assertNotContains(reader, "舊版模型")

    def test_bulk_action_asks_first_then_deletes_only_the_selected_models(self):
        action = {
            "action": "delete_selected",
            "_selected_action": [self.old.pk, self.older.pk],
        }
        changelist = reverse("admin:books_llmmodel_changelist")

        confirm = self.client.post(changelist, action)
        self.assertEqual(confirm.status_code, 200)
        self.assertContains(confirm, "更舊的模型")
        self.assertEqual(LlmModel.objects.count(), 3)  # 還沒按下確認

        done = self.client.post(changelist, {**action, "post": "yes"})
        self.assertEqual(done.status_code, 302)
        self.assertEqual(list(LlmModel.objects.values_list("pk", flat=True)), [self.keep.pk])

    def test_deletion_is_written_to_the_admin_log(self):
        self.client.post(self.delete_url(self.old), {"post": "yes"})

        entry = LogEntry.objects.get(
            action_flag=DELETION, content_type=ContentType.objects.get_for_model(LlmModel),
        )
        self.assertEqual((entry.user_id, entry.object_id, entry.object_repr), (self.root.pk, str(self.old.pk), "舊版模型"))

    def test_staff_can_delete_only_with_the_django_delete_permission(self):
        staff = User.objects.create_user(birth_date="1990-01-01", username="llm-staff", password=None, is_staff=True)
        staff.user_permissions.add(*Permission.objects.filter(
            content_type=ContentType.objects.get_for_model(LlmModel),
            codename__in=["view_llmmodel", "change_llmmodel"],
        ))
        self.client.force_login(staff)
        changelist = reverse("admin:books_llmmodel_changelist")
        bulk = {"action": "delete_selected", "_selected_action": [self.old.pk], "post": "yes"}

        self.assertEqual(self.client.get(self.delete_url(self.old)).status_code, 403)
        self.assertEqual(self.client.post(self.delete_url(self.old), {"post": "yes"}).status_code, 403)
        self.client.post(changelist, bulk)  # 沒有刪除權限時，批次刪除根本不是可用的動作
        self.assertTrue(LlmModel.objects.filter(pk=self.old.pk).exists())

        staff.user_permissions.add(Permission.objects.get(codename="delete_llmmodel"))
        self.client.force_login(User.objects.get(pk=staff.pk))  # 重新載入，避免權限快取
        self.assertEqual(self.client.post(self.delete_url(self.old), {"post": "yes"}).status_code, 302)
        self.assertFalse(LlmModel.objects.filter(pk=self.old.pk).exists())

    def test_only_llm_models_lose_the_no_hard_delete_rule(self):
        request = RequestFactory().get("/admin/")
        request.user = self.root

        self.assertTrue(admin.site._registry[LlmModel].has_delete_permission(request, self.old))
        self.assertFalse(admin.site._registry[Genre].has_delete_permission(request))
        self.assertFalse(admin.site._registry[Book].has_delete_permission(request))
