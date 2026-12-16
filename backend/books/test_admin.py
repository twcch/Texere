"""內容表單重整不能解除擁有者、父作品與生成中的編輯鎖。"""
from django.contrib import admin
from django.core.cache import cache
from django.test import RequestFactory, TestCase
from django.urls import reverse

from accounts.models import User

from .models import Book, Chapter, Character, Prop
from .utils import count_chars


class ContentAdminTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.root = User.objects.create_superuser(birth_date="1990-01-01", username="content-admin", password=None)
        cls.book = Book.objects.create(owner=cls.root, title="會員作品")
        cls.chapter = Chapter.objects.create(book=cls.book, order=1, title="既有章名")
        cls.character = Character.objects.create(book=cls.book, name="角色")
        cls.prop = Prop.objects.create(book=cls.book, name="物件")

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.client.force_login(self.root)
        self.request = RequestFactory().get("/admin/")
        self.request.user = self.root

    def test_established_ownership_and_parent_fields_remain_readonly(self):
        for obj, field in ((self.book, "owner"), (self.chapter, "book"), (self.character, "book"), (self.prop, "book")):
            with self.subTest(model=type(obj).__name__):
                model_admin = admin.site._registry[type(obj)]
                self.assertNotIn(field, model_admin.get_form(self.request, obj).base_fields)
                self.assertFalse(model_admin.has_delete_permission(self.request, obj))

    def test_generating_chapter_ignores_forged_content_and_identity_changes(self):
        self.chapter.status = Chapter.Status.GENERATING
        self.chapter.content = "生成前稿件"
        self.chapter.save()
        response = self.client.post(
            reverse("admin:books_chapter_change", args=[self.chapter.pk]),
            {"title": "竄改章名", "order": 9, "prompt": "竄改提示", "content": "竄改正文"},
        )
        self.assertEqual(response.status_code, 302)
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.status, Chapter.Status.GENERATING)
        self.assertEqual(self.chapter.title, "既有章名")
        self.assertEqual(self.chapter.order, 1)
        self.assertEqual(self.chapter.prompt, "")
        self.assertEqual(self.chapter.content, "生成前稿件")

    def test_editable_chapter_content_updates_word_count_and_state(self):
        response = self.client.post(
            reverse("admin:books_chapter_change", args=[self.chapter.pk]),
            {"title": "既有章名", "order": 1, "prompt": "", "content": "人工修訂正文。"},
        )
        self.assertEqual(response.status_code, 302)
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.word_count, count_chars("人工修訂正文。"))
        self.assertEqual(self.chapter.status, Chapter.Status.DONE)
