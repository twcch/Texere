"""後台對話統計與會員私密內容的存取界線。"""
from django.contrib import admin
from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.test import RequestFactory, TestCase
from django.urls import reverse

from accounts.models import User
from books.models import Book, LlmModel

from .models import Conversation, Message


class ConversationAdminTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.root = User.objects.create_superuser(birth_date="1990-01-01", username="chat-admin", password=None)
        cls.viewer = User.objects.create_user(birth_date="1990-01-01", username="chat-viewer", is_staff=True)
        cls.viewer.user_permissions.add(Permission.objects.get(codename="view_conversation"))
        cls.book = Book.objects.create(owner=cls.root, title="作品")
        cls.model = LlmModel.objects.create(name="模型", vendor="Test", openrouter_id="test/model")
        cls.empty = Conversation.objects.create(owner=cls.root, book=cls.book, model=cls.model)
        cls.conversation = Conversation.objects.create(
            owner=cls.root, book=cls.book, model=cls.model, title="待查對話",
        )
        Message.objects.bulk_create([
            Message(conversation=cls.conversation, role=Message.Role.USER, content="只供管理員查閱的私密訊息"),
            Message(conversation=cls.conversation, role=Message.Role.ASSISTANT, content="回覆一", charged_credits=2),
            Message(conversation=cls.conversation, role=Message.Role.ASSISTANT, content="回覆二", charged_credits=7),
        ])

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.model_admin = admin.site._registry[Conversation]
        self.request = RequestFactory().get("/admin/")
        self.request.user = self.root

    def test_counts_balances_and_related_labels_share_one_query(self):
        with self.assertNumQueries(1):
            rows = {row.pk: row for row in self.model_admin.get_queryset(self.request)}
        with self.assertNumQueries(0):
            self.assertEqual(self.model_admin.message_count(rows[self.empty.pk]), 0)
            self.assertEqual(self.model_admin.spent_credits(rows[self.empty.pk]), 0)
            self.assertEqual(self.model_admin.message_count(rows[self.conversation.pk]), 3)
            self.assertEqual(self.model_admin.spent_credits(rows[self.conversation.pk]), 9)
            for row in rows.values():
                self.assertEqual(row.owner.username, self.root.username)
                self.assertEqual(row.book.title, self.book.title)
                self.assertEqual(row.model.name, self.model.name)

    def test_only_superusers_can_read_message_bodies(self):
        url = reverse("admin:chat_conversation_change", args=[self.conversation.pk])
        self.client.force_login(self.viewer)
        response = self.client.get(url)
        self.assertContains(response, "待查對話")
        self.assertNotContains(response, "只供管理員查閱的私密訊息")
        self.client.force_login(self.root)
        self.assertContains(self.client.get(url), "只供管理員查閱的私密訊息")

    def test_readonly_conversation_cannot_be_forged_through_admin_post(self):
        self.client.force_login(self.root)
        url = reverse("admin:chat_conversation_change", args=[self.conversation.pk])
        self.assertEqual(self.client.post(url, {"title": "竄改"}).status_code, 403)
        self.assertEqual(self.client.get(reverse("admin:chat_conversation_add")).status_code, 403)
        self.conversation.refresh_from_db()
        self.assertEqual(self.conversation.title, "待查對話")
