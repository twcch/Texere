"""整本複製保留創作內容，副本的資料與出場關聯都必須獨立。"""
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import OperationalError
from django.test import Client, TestCase
from django.urls import reverse

from accounts.models import CreditTransaction
from audit.models import ActivityLog, AiCallLog
from chat.models import Conversation, Message
from core.testing import lock_conflict

from .models import (
    Book,
    BookPromptDetail,
    Chapter,
    ChapterPromptDetail,
    Character,
    CharacterPromptDetail,
    Genre,
    LlmModel,
    Prop,
    PropPromptDetail,
)

User = get_user_model()


class BookDuplicateTests(TestCase):
    """從 API 複製完整作品，包含草稿、細項與出場章節。"""

    @classmethod
    def setUpTestData(cls):
        """用不連續排序及不同狀態，避免只驗證最簡單的空白作品。"""
        cls.user = User.objects.create_user(birth_date="1990-01-01", username="copy-author", credits=0)
        cls.other_user = User.objects.create_user(birth_date="1990-01-01", username="copy-outsider")
        cls.genre = Genre.objects.create(name="複製測試分類", is_active=False)
        cls.model = LlmModel.objects.create(
            name="原作模型", vendor="測試", openrouter_id="test/copy", is_active=False,
        )
        cls.book = Book.objects.create(
            owner=cls.user, title="山海紀行", genre=cls.genre,
            blurb="  原作簡介\n第二行  ", global_prompt="保留原本的世界觀。",
            default_model=cls.model, is_public=True, is_finished=True, sort_order=8,
        )
        cls.done = Chapter.objects.create(
            book=cls.book, order=2, title="初遇", volume="卷一", prompt="本章補充提示",
            content="第一段。\n\n第二段。", status=Chapter.Status.DONE,
            word_count=10, model_used=cls.model,
        )
        cls.draft = Chapter.objects.create(
            book=cls.book, order=5, title="尚未定稿", prompt="草稿提示",
            content="作者手寫的草稿。", status=Chapter.Status.DRAFT,
            prior_status=Chapter.Status.DONE, word_count=9,
        )
        cls.lead = Character.objects.create(
            book=cls.book, role=Character.Role.LEAD, name="阿青", summary="旅人",
            profile="角色補充設定", ai_notes="已得到信物。", sort_order=4,
        )
        cls.support = Character.objects.create(
            book=cls.book, role=Character.Role.MAIN, name="守門人",
            summary="只在初遇登場", profile="配角設定", ai_notes="曾提供指引。",
            sort_order=12,
        )
        cls.support.chapters.add(cls.done)
        cls.prop = Prop.objects.create(
            book=cls.book, name="玉佩", summary="家傳信物", profile="有一道裂痕。",
            sort_order=7,
        )
        cls.prop.chapters.add(cls.done, cls.draft)
        cls.global_prop = Prop.objects.create(book=cls.book, name="山城", sort_order=10)
        for parent in (cls.book, cls.done, cls.draft, cls.lead, cls.support, cls.prop):
            parent.prompt_details.create(label="設定", value="第一行\n第二行", sort_order=9)
            parent.prompt_details.create(label="", value="  保留空白  ", sort_order=2)
            parent.prompt_details.create(label="空欄", value="", sort_order=14)

    def setUp(self):
        # 全站設定走程序內快取；不留給下一個測試模組（曾讓 core.test_seo_metadata 的 setUpTestData 失敗）。
        cache.clear()
        self.addCleanup(cache.clear)
        """每次測試從作者已登入開始。"""
        self.client.force_login(self.user)
        self.url = reverse("api:book_duplicate", args=[self.book.pk])

    def duplicate(self, book=None):
        """經由正式端點建立副本，回傳可供後續比對的資料列。"""
        response = self.client.post(
            reverse("api:book_duplicate", args=[(book or self.book).pk]),
        )
        self.assertEqual(response.status_code, 201, response.content)
        copy = Book.objects.get(pk=response.json()["id"])
        self.assertEqual(response.json()["title"], copy.title)
        self.assertEqual(response.json()["url"], reverse("books:studio", args=[copy.pk]))
        return copy

    def assert_details_copied(self, original, copy):
        """細項文字和排序保留，但不能共用同一筆資料。"""
        fields = ("label", "value", "sort_order")
        self.assertEqual(
            list(original.prompt_details.values_list(*fields)),
            list(copy.prompt_details.values_list(*fields)),
        )
        self.assertTrue(set(original.prompt_details.values_list("pk", flat=True)).isdisjoint(
            copy.prompt_details.values_list("pk", flat=True),
        ))

    def test_copies_book_and_all_chapters_as_private(self):
        """公開完結作品也產生私人副本；章次、草稿與生成模型完整保留。"""
        original_values = Book.objects.filter(pk=self.book.pk).values().get()
        copy = self.duplicate()

        self.assertNotEqual(copy.pk, self.book.pk)
        self.assertEqual(copy.title, "山海紀行（副本）")
        self.assertFalse(copy.is_public)
        self.assertEqual(copy.sort_order, 0)
        for field in ("owner_id", "genre_id", "blurb", "global_prompt", "default_model_id", "is_finished"):
            self.assertEqual(getattr(copy, field), getattr(self.book, field), field)
        self.assert_details_copied(self.book, copy)
        self.assertEqual(copy.chapters.count(), 2)
        chapter_fields = ("order", "volume", "title", "prompt", "content", "status", "word_count", "model_used_id")
        for original, copied in zip(self.book.chapters.all(), copy.chapters.all()):
            with self.subTest(chapter=original.order):
                self.assertNotEqual(copied.pk, original.pk)
                for field in chapter_fields:
                    self.assertEqual(getattr(copied, field), getattr(original, field), field)
                self.assertEqual(copied.prior_status, "")
                self.assert_details_copied(original, copied)
        self.assertEqual(Book.objects.filter(pk=self.book.pk).values().get(), original_values)

    def test_audit_records_source_and_copy_without_creative_content(self):
        """稽核可以追溯來源與副本，不把作者內容寫入活動明細。"""
        copy = self.duplicate()

        event = ActivityLog.objects.get(action="book.duplicated")
        self.assertEqual(event.actor_id, self.user.pk)
        self.assertEqual(event.target_type, "book")
        self.assertEqual(event.target_id, str(copy.pk))
        self.assertEqual(event.target_repr, f"作品 #{copy.pk}")
        self.assertTrue(event.succeeded)
        self.assertEqual(event.status_code, 201)
        self.assertEqual(event.details, {
            "route_parameters": {"book_id": self.book.pk},
            "source_book_id": self.book.pk,
        })

    def test_copies_characters_props_and_remaps_chapter_membership(self):
        """出場章節只指向副本；留空代表全書出場的設定繼續留空。"""
        copy = self.duplicate()
        original_ids = set(self.book.chapters.values_list("pk", flat=True))

        self.assertEqual(copy.characters.count(), 2)
        self.assertEqual(copy.props.count(), 2)
        for kind, fields in (
            ("characters", ("role", "name", "summary", "profile", "ai_notes", "sort_order")),
            ("props", ("name", "summary", "profile", "sort_order")),
        ):
            for original in getattr(self.book, kind).all():
                copied = getattr(copy, kind).get(name=original.name)
                with self.subTest(kind=kind, name=original.name):
                    self.assertNotEqual(copied.pk, original.pk)
                    for field in fields:
                        self.assertEqual(getattr(copied, field), getattr(original, field), field)
                    self.assert_details_copied(original, copied)
                    self.assertEqual(
                        list(copied.chapters.values_list("order", flat=True)),
                        list(original.chapters.values_list("order", flat=True)),
                    )
                    self.assertFalse(copied.chapters.exclude(book=copy).exists())
                    self.assertTrue(original_ids.isdisjoint(copied.chapters.values_list("pk", flat=True)))

    def test_editing_copy_and_deleting_its_children_leave_original_intact(self):
        """新稿、設定與出場關聯的修改，不回寫原作。"""
        copy = self.duplicate()
        copy.title = "不同的故事"
        copy.save(update_fields=["title"])
        copy.prompt_details.update(value="副本世界觀")
        copy.chapters.filter(order=self.done.order).update(content="副本新稿")
        copy.characters.get(name=self.support.name).chapters.clear()
        copy.props.get(name=self.prop.name).delete()

        self.book.refresh_from_db()
        self.done.refresh_from_db()
        self.assertEqual(self.book.title, "山海紀行")
        self.assertEqual(self.done.content, "第一段。\n\n第二段。")
        self.assertFalse(self.book.prompt_details.filter(value="副本世界觀").exists())
        self.assertEqual(list(self.support.chapters.all()), [self.done])
        self.assertTrue(Prop.objects.filter(pk=self.prop.pk).exists())

    def test_editing_original_and_deleting_it_leave_copy_usable(self):
        """副本不能因為原作修改或整本刪除而失去內容。"""
        copy = self.duplicate()
        self.book.chapters.filter(pk=self.done.pk).update(content="原作改寫")
        self.book.characters.filter(pk=self.lead.pk).update(ai_notes="原作新註記")
        self.assertEqual(copy.chapters.get(order=2).content, "第一段。\n\n第二段。")
        self.assertEqual(copy.characters.get(role=Character.Role.LEAD).ai_notes, "已得到信物。")
        self.book.delete()

        copy.refresh_from_db()
        self.assertEqual(copy.chapters.count(), 2)
        self.assertEqual(copy.characters.count(), 2)
        self.assertEqual(copy.props.count(), 2)
        self.assertEqual(copy.props.get(name="玉佩").chapters.count(), 2)
        self.assertEqual(copy.prompt_details.count(), 3)

    def test_deleting_copy_leaves_original_relations_intact(self):
        """刪掉副本只會清掉副本自己的關聯。"""
        copy = self.duplicate()
        copy.delete()

        self.book.refresh_from_db()
        self.assertEqual(self.book.chapters.count(), 2)
        self.assertEqual(self.book.characters.count(), 2)
        self.assertEqual(self.book.props.count(), 2)
        self.assertEqual(self.prop.chapters.count(), 2)
        self.assertEqual(self.book.prompt_details.count(), 3)

    def test_copy_does_not_charge_or_duplicate_history(self):
        """零點數也能複製；帳務、AI 呼叫和聊天室歷史仍只有原本的紀錄。"""
        CreditTransaction.objects.create(user=self.user, action="舊生成紀錄", delta=-5)
        ai_log = AiCallLog.objects.create(
            actor=self.user, target_type="book", target_id=str(self.book.pk),
            response_text="原本的 AI 呼叫內容",
        )
        conversation = Conversation.objects.create(owner=self.user, book=self.book, title="聊原作")
        Message.objects.create(conversation=conversation, role=Message.Role.USER, content="原作內容")
        before = {
            model: list(model.objects.values_list("pk", flat=True))
            for model in (CreditTransaction, AiCallLog, Conversation, Message)
        }

        copy = self.duplicate()

        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 0)
        for model, ids in before.items():
            self.assertEqual(list(model.objects.values_list("pk", flat=True)), ids)
        self.assertFalse(copy.chat_conversations.exists())
        ai_log.refresh_from_db()
        conversation.refresh_from_db()
        self.assertEqual(ai_log.target_id, str(self.book.pk))
        self.assertEqual(conversation.book_id, self.book.pk)

    def test_requires_login(self):
        """未登入請求不能建立副本。"""
        self.client.logout()
        count = Book.objects.count()

        response = self.client.post(self.url)

        self.assertRedirects(
            response, f"{reverse('accounts:login')}?next={self.url}",
            fetch_redirect_response=False,
        )
        self.assertEqual(Book.objects.count(), count)

    def test_other_users_cannot_copy_even_a_public_book(self):
        """公開閱讀權不等於可複製作者的草稿及私有設定。"""
        self.client.force_login(self.other_user)
        count = Book.objects.count()

        response = self.client.post(self.url)

        self.assertEqual(response.status_code, 404)
        self.assertEqual(Book.objects.count(), count)

    def test_unknown_book_is_404(self):
        """不存在的作品使用一般的 404 回應。"""
        response = self.client.post(reverse("api:book_duplicate", args=[self.book.pk + 1000]))
        self.assertEqual(response.status_code, 404)

    def test_requires_post(self):
        """讀取與其他寫入方法不能意外建立副本。"""
        count = Book.objects.count()
        for method in ("get", "head", "put", "patch", "delete"):
            with self.subTest(method=method):
                response = getattr(self.client, method)(self.url)
                self.assertEqual(response.status_code, 405)
                self.assertEqual(Book.objects.count(), count)

    def test_requires_valid_csrf_token(self):
        """帶登入 cookie 的跨站 POST 仍須通過 CSRF。"""
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        count = Book.objects.count()

        self.assertEqual(client.post(self.url).status_code, 403)
        self.assertEqual(Book.objects.count(), count)
        client.get(reverse("books:my_books"))
        token = client.cookies[settings.CSRF_COOKIE_NAME].value
        response = client.post(self.url, HTTP_X_CSRFTOKEN=token)
        self.assertEqual(response.status_code, 201)

    def test_generating_chapter_rejects_whole_copy(self):
        """任何一章正在生成，就不能留下部分完成的副本。"""
        self.book.chapters.filter(pk=self.draft.pk).update(status=Chapter.Status.GENERATING)
        models = (Book, Chapter, Character, Prop, BookPromptDetail, ChapterPromptDetail,
                  CharacterPromptDetail, PropPromptDetail)
        before = {model: list(model.objects.order_by("pk").values()) for model in models}

        response = self.client.post(self.url)

        self.assertEqual(response.status_code, 409)
        self.assertIn("message", response.json()["error"])
        for model, rows in before.items():
            self.assertEqual(list(model.objects.order_by("pk").values()), rows, model.__name__)
        self.draft.refresh_from_db()
        self.assertEqual(self.draft.status, Chapter.Status.GENERATING)

    def test_late_failure_rolls_back_all_copied_rows(self):
        """已寫入章節、角色及關聯後發生錯誤，仍不留下半本副本。"""
        from .duplication import duplicate_book

        models = (
            Book, Chapter, Character, Prop, BookPromptDetail, ChapterPromptDetail,
            CharacterPromptDetail, PropPromptDetail,
            Character.chapters.through, Prop.chapters.through,
        )
        before = {model: list(model.objects.order_by("pk").values()) for model in models}

        def fail_prop_creation(*args, **kwargs):
            """在交易確實已寫入部分內容後，模擬物件儲存失敗。"""
            self.assertEqual(Book.objects.count(), len(before[Book]) + 1)
            self.assertEqual(Chapter.objects.count(), len(before[Chapter]) + 2)
            self.assertEqual(Character.objects.count(), len(before[Character]) + 2)
            self.assertGreater(Character.chapters.through.objects.count(),
                               len(before[Character.chapters.through]))
            raise RuntimeError("模擬寫入失敗")

        with patch.object(Prop.objects, "bulk_create", side_effect=fail_prop_creation):
            with self.assertRaisesMessage(RuntimeError, "模擬寫入失敗"):
                duplicate_book(self.book)

        for model, rows in before.items():
            self.assertEqual(list(model.objects.order_by("pk").values()), rows, model.__name__)

    def test_lock_conflict_asks_the_author_to_retry_and_leaves_no_copy(self):
        """複製期間發生鎖定衝突，回「稍後再試」而不是 500。"""
        books_before = Book.objects.count()
        self.client.raise_request_exception = False   # 沒接住的例外照正式環境回 500，不要在測試裡直接炸開

        with patch("books.duplication._copy_chapters", side_effect=lock_conflict()):
            response = self.client.post(self.url)

        self.assertEqual(response.status_code, 409, response.content)
        self.assertEqual(response.json()["error"]["message"], "小說本未能複製，請稍後再試。")
        self.assertEqual(Book.objects.count(), books_before)

    def test_other_database_failures_are_not_reported_as_busy(self):
        """連線中斷這類錯誤不是「稍後再試」就會好的事，要照常往外丟，讓它被記錄下來。"""
        with patch("books.duplication._copy_chapters", side_effect=OperationalError("connection lost")):
            with self.assertRaisesMessage(OperationalError, "connection lost"):
                self.client.post(self.url)

    def test_repeated_copies_use_distinct_titles(self):
        """同一原作連續複製時，標題足以在書櫃中區分。"""
        titles = [self.duplicate().title for _ in range(3)]
        self.assertEqual(titles, ["山海紀行（副本）", "山海紀行（副本 2）", "山海紀行（副本 3）"])

    def test_title_suffix_fits_maximum_length(self):
        """原作書名已達上限時，連同編號的後綴仍須完整。"""
        self.book.title = "長" * Book._meta.get_field("title").max_length
        self.book.save(update_fields=["title"])

        for suffix in ("（副本）", "（副本 2）"):
            copy = self.duplicate()
            self.assertEqual(len(copy.title), 100)
            self.assertEqual(copy.title, "長" * (100 - len(suffix)) + suffix)

    def test_empty_book_with_null_references_stays_empty(self):
        """未選分類與模型的空書，不會被複製流程擅自塞入章節或角色。"""
        empty = Book.objects.create(owner=self.user, title="空白作品")

        copy = self.duplicate(empty)

        self.assertIsNone(copy.genre_id)
        self.assertIsNone(copy.default_model_id)
        self.assertFalse(copy.chapters.exists())
        self.assertFalse(copy.characters.exists())
        self.assertFalse(copy.props.exists())
        self.assertFalse(copy.prompt_details.exists())
        self.assertFalse(copy.is_finished)
