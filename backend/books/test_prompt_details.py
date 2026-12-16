"""手動儲存與 AI 補完共用的細項替換必須完整提交，失敗時保留作者原稿。"""
from django.db import IntegrityError
from django.test import TestCase

from accounts.models import User

from .models import Book, Chapter, Character, Prop
from .utils import replace_prompt_details


class PromptDetailReplacementTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        author = User.objects.create_user(birth_date="1990-01-01", username="prompt-detail-author")
        cls.book = Book.objects.create(owner=author, title="細項交易")
        cls.chapter = Chapter.objects.create(book=cls.book, order=1)
        cls.character = Character.objects.create(book=cls.book, name="角色")
        cls.prop = Prop.objects.create(book=cls.book, name="物件")

    def resources(self):
        return (self.book, self.chapter, self.character, self.prop)

    def test_failed_insert_preserves_original_rows_and_order_for_every_editor(self):
        for resource in self.resources():
            with self.subTest(editor=type(resource).__name__):
                manager = resource.prompt_details
                original = manager.create(label="原欄位", value="作者原稿\n  保留縮排", sort_order=4)
                # 第二列違反 NOT NULL；整批新增失敗時，前面的刪除也必須回滾。
                with self.assertRaises(IntegrityError):
                    replace_prompt_details(manager, [
                        {"label": "新欄位", "value": "新內容"},
                        {"label": "無效列", "value": None},
                    ])
                self.assertEqual(
                    list(manager.values_list("pk", "label", "value", "sort_order")),
                    [(original.pk, original.label, original.value, original.sort_order)],
                )

    def test_replacement_preserves_author_text_blank_values_and_requested_order(self):
        rows = [
            {"label": " 尚未填寫 ", "value": ""},
            {"label": "劇情", "value": "原文\n  作者的縮排與空白  "},
        ]
        for resource in self.resources():
            with self.subTest(editor=type(resource).__name__):
                manager = resource.prompt_details
                manager.create(label="舊欄位", value="舊內容")
                replace_prompt_details(manager, rows)
                self.assertEqual(
                    list(manager.values_list("label", "value", "sort_order")),
                    [(row["label"], row["value"], index) for index, row in enumerate(rows)],
                )

    def test_empty_replacement_clears_the_requested_editor_only(self):
        for resource in self.resources():
            resource.prompt_details.create(label="原欄位", value="原內容")
        replace_prompt_details(self.chapter.prompt_details, [])
        self.assertFalse(self.chapter.prompt_details.exists())
        for resource in (self.book, self.character, self.prop):
            self.assertEqual(resource.prompt_details.count(), 1)
