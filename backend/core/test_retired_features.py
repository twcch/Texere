"""社群、徽章、章節留言、作品書評、作品排行榜、作品經營、金幣與兌換、本機模型退役：入口停用、資料表與文案移除，
以及舊資料庫升級時的保留邊界。"""
import json
import math
from decimal import Decimal
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

import requests
from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.core.management import get_commands
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.db.models import Q
from django.test import TestCase, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import NoReverseMatch, reverse
from django.utils import timezone

from accounts.lifecycle import account_export
from books import services
from books.catalog_cache import catalog_version
from books.discovery import SORTS
from books.experience_models import InboxPreference
from books.inbox import KINDS, sources
from books.llm.contracts import LlmError
from books.models import Book, Chapter, LlmModel
from books.navigation import reader_return_url
from books.reader_models import BookBookmark
from books.testing import publish_chapters
from chat.models import Conversation
from core.defaults import DEFAULT_SITE_TEXTS
from core.models import SiteText

# 移除金幣前的帳號、付款與兌換遷移點：較早退役功能的升級測試一律停在這裡，才能建立當時仍有金幣欄位的舊資料。
PRE_COIN_PINS = (
    ("accounts", "0015_user_avatar"), ("payments", "0003_paymentorder_return_task"), ("shop", "0001_initial"),
)
# 移除書評前的遷移點：較早退役功能的升級測試停在這裡，才能核對當時仍保留的書評與收件匣回執。
BEFORE_REVIEW_REMOVAL = (
    ("books", "0031_remove_chapter_comments"), ("core", "0079_remove_chapter_comment_texts"), *PRE_COIN_PINS,
)
# 移除排行榜前的遷移點：書評升級測試停在這裡，才能核對 0080 改寫過、之後隨排行榜刪除的排行說明。
BEFORE_RANKING_REMOVAL = (("books", "0032_remove_book_reviews"), ("core", "0080_remove_book_review_texts"), *PRE_COIN_PINS)
# 移除金幣、兌換、付費章節與作品經營前的遷移點。
BEFORE_COIN_REMOVAL = (("books", "0032_remove_book_reviews"), ("core", "0081_remove_ranking_texts"), *PRE_COIN_PINS)


def retired_tables():
    return [
        table for table in connection.introspection.table_names()
        if table.startswith(("community_", "achievements_"))
    ]


class RetiredFeatureRuntimeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user(
            username="retired-feature-member", birth_date="1990-01-01",
        )
        cls.book = Book.objects.create(owner=cls.user, title="持續運作的星際書店", is_public=True)
        publish_chapters(Chapter.objects.create(
            book=cls.book, status=Chapter.Status.DONE, title="故事開場", content="保留的公開章節。",
        ))

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_old_read_and_write_routes_are_404_for_visitors_and_members(self):
        paths = (
            "/community/", "/community/topics/1/", "/community/members/1/",
            "/community/notifications/", "/community/example/new/",
            "/achievements/", "/my/achievements/",
        )
        for authenticated in (False, True):
            if authenticated:
                self.client.force_login(self.user)
            for path in paths:
                with self.subTest(authenticated=authenticated, path=path):
                    self.assertEqual(self.client.get(path).status_code, 404)
                    self.assertEqual(self.client.post(path, {"body": "不接受退役功能寫入"}).status_code, 404)

    def test_navigation_and_member_pages_do_not_link_or_load_retired_features(self):
        self.client.force_login(self.user)
        for name in ("books:home", "books:shelf", "accounts:account", "books:inbox"):
            response = self.client.get(reverse(name))
            self.assertEqual(response.status_code, 200)
            for fragment in (
                'href="/community/', 'href="/achievements/', 'href="/my/achievements/',
                "css/community.css", "css/achievements.css", "js/community.js",
            ):
                with self.subTest(page=name, fragment=fragment):
                    self.assertNotContains(response, fragment)

    def test_retired_apps_have_no_models_commands_or_grantable_permissions(self):
        for label in ("community", "achievements"):
            self.assertEqual(list(apps.get_app_config(label).get_models()), [])
        self.assertNotIn("evaluate_achievements", get_commands())
        self.assertFalse(Permission.objects.filter(
            content_type__app_label__in=("community", "achievements"),
        ).exists())
        self.assertEqual(retired_tables(), [])

    def test_inbox_only_uses_retained_sources_and_rejects_retired_source(self):
        InboxPreference.objects.create(user=self.user, updates=True)
        with CaptureQueriesContext(connection) as queries:
            rows, _ = sources(self.user)
            for queryset in rows.values():
                queryset.count()
        self.assertEqual(set(rows), KINDS)
        self.assertNotIn("community", {field.name for field in InboxPreference._meta.fields})
        self.assertFalse(any(
            "community_" in query["sql"] or "achievements_" in query["sql"] for query in queries
        ))
        self.client.force_login(self.user)
        response = self.client.post(reverse("books:inbox_open", args=["community", 1]))
        self.assertEqual(response.status_code, 404)


COMMENT_TABLES = {"books_chaptercomment", "books_chaptercommentreport"}


class RetiredChapterCommentRuntimeTests(TestCase):
    """章節留言退役：舊網址一律 404，閱讀頁與會員頁不再有入口，模型、權限、文案與匯出欄位都已移除。"""

    @classmethod
    def setUpTestData(cls):
        cls.author = get_user_model().objects.create_user(username="retired-comment-author", birth_date="1990-01-01")
        cls.reader = get_user_model().objects.create_user(username="retired-comment-reader", birth_date="1990-01-01")
        cls.book = Book.objects.create(owner=cls.author, title="留言退役後仍公開的作品", is_public=True)
        cls.chapter = publish_chapters(Chapter.objects.create(
            book=cls.book, status=Chapter.Status.DONE, title="仍可閱讀的章節", content="保留的公開正文。",
        ))

    def test_old_comment_routes_are_404_for_visitors_readers_and_authors(self):
        base = f"/books/{self.book.pk}/chapters/{self.chapter.pk}/comments/"
        paths = (
            base, base + "post/",
            *(f"{base}1/{action}/" for action in ("replies", "reply", "report", "delete", "visibility")),
            "/my/comments/",
        )
        for user in (None, self.reader, self.author):
            if user is not None:
                self.client.force_login(user)
            for path in paths:
                with self.subTest(user=getattr(user, "username", "visitor"), path=path):
                    self.assertEqual(self.client.get(path).status_code, 404)
                    self.assertEqual(self.client.post(path, {"body": "不接受留言寫入"}).status_code, 404)

    def test_reader_and_member_pages_have_no_comment_entry(self):
        reader = reverse("books:reader_chapter", args=[self.book.pk, 1])
        pages = [(None, reader)] + [(self.author, url) for url in (
            reader, reverse("books:home"), reverse("books:inbox"), reverse("accounts:account"),
        )]
        for user, url in pages:
            if user is not None:
                self.client.force_login(user)
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200)
            for fragment in ("/comments/", "css/comments.css", "章節留言", "收到的留言"):
                with self.subTest(url=url, fragment=fragment):
                    self.assertNotContains(response, fragment)

    def test_models_tables_permissions_texts_inbox_and_export_drop_comments(self):
        for name in ("ChapterComment", "ChapterCommentReport"):
            with self.assertRaises(LookupError):
                apps.get_model("books", name)
        self.assertFalse(COMMENT_TABLES & set(connection.introspection.table_names()))
        self.assertFalse(Permission.objects.filter(
            content_type__app_label="books", content_type__model__in=("chaptercomment", "chaptercommentreport"),
        ).exists())
        self.assertNotIn("comments", KINDS)
        self.assertFalse(SiteText.objects.filter(Q(key__startswith="comment.") | Q(key="inbox.comments")).exists())
        self.assertNotIn("chapter_comments", account_export(self.reader))


class OldSchemaUpgradeMixin:
    """先把資料庫退回 `before` 的遷移點並取得當時的模型；`upgrade()` 升到 `after`（未設定即最新），測試結束再升回目前的 schema。"""

    before = ()
    after = ()

    def setUp(self):
        super().setUp()
        cache.clear()
        self.leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
        self.addCleanup(self.restore_current_schema)
        self.old_apps = self.migrate_to(self.before)

    def migrate_to(self, nodes):
        """列出的 app 停在指定遷移，其餘 app 升到最新；回傳該狀態的歷史模型。"""
        replaced = {label for label, _ in nodes}
        targets = [target for target in self.leaves if target[0] not in replaced] + list(nodes)
        executor = MigrationExecutor(connection)
        executor.migrate(targets)
        return executor.loader.project_state(targets).apps

    def upgrade(self):
        return self.migrate_to(self.after)

    def restore_current_schema(self):
        MigrationExecutor(connection).migrate(self.leaves)
        cache.clear()


class RetiredFeatureUpgradeTests(OldSchemaUpgradeMixin, TransactionTestCase):
    """從含社群資料的舊 schema 升級；刪除範圍不得波及作品、會員、帳本與稽核。"""

    before = (
        ("community", "0003_admin_field_labels"),
        ("achievements", "0002_seed_achievements"),
        ("books", "0028_book_cover_image"),
        ("core", "0074_media_texts"),
        ("advertising", "0002_initial_placements"),
        *PRE_COIN_PINS,
    )
    after = BEFORE_REVIEW_REMOVAL

    def test_upgrade_removes_feature_data_but_keeps_business_rows_custom_text_and_audit(self):
        old = self.old_apps
        user = old.get_model("accounts", "User").objects.create(
            username="retirement-upgrade-member", birth_date="1990-01-01", credits=120, coins=250,
        )
        book = old.get_model("books", "Book").objects.create(owner_id=user.pk, title="必須保留的作品")
        ledger = old.get_model("accounts", "CoinTransaction").objects.create(
            user_id=user.pk, action="保留的歷史入帳", delta=250, balance_after=250,
        )
        board = old.get_model("community", "Board").objects.create(slug="retirement-board", name="待移除版區")
        board.moderators.add(user)
        topic = old.get_model("community", "Topic").objects.create(
            board=board, author_id=user.pk, title="待移除主題", body="舊社群正文",
        )
        reply = old.get_model("community", "Reply").objects.create(
            topic=topic, author_id=user.pk, body="舊回覆",
        )
        old.get_model("community", "TopicLike").objects.create(topic=topic, user_id=user.pk)
        old.get_model("community", "TopicSubscription").objects.create(topic=topic, user_id=user.pk)
        old.get_model("community", "Notification").objects.create(
            topic=topic, reply=reply, actor_id=user.pk, recipient_id=user.pk,
        )
        old.get_model("community", "Report").objects.create(topic=topic, reporter_id=user.pk, reason="舊檢舉")
        old.get_model("community", "SubmissionReceipt").objects.create(
            topic=topic, user_id=user.pk, request_key=uuid4(), fingerprint="retired", kind="topic",
        )
        achievement = old.get_model("achievements", "Achievement").objects.create(
            code="retirement-badge", name="待移除徽章",
        )
        old.get_model("achievements", "AchievementRule").objects.create(
            achievement=achievement, metric="forum_topics", threshold=1,
        )
        old.get_model("achievements", "UserAchievement").objects.create(user_id=user.pk, achievement=achievement)
        old.get_model("books", "InboxPreference").objects.create(user_id=user.pk, community=True, updates=False)
        receipt_model = old.get_model("books", "InboxReceipt")
        receipt_model.objects.create(user_id=user.pk, kind="community", source_id=topic.pk)
        retained_receipt = receipt_model.objects.create(user_id=user.pk, kind="updates", source_id=book.pk)
        text_model = old.get_model("core", "SiteText")
        for key in ("community.retirement-custom", "achievements.retirement-custom", "nav.my_badges"):
            text_model.objects.update_or_create(key=key, defaults={"text": "待移除自訂文字"})
        text_model.objects.update_or_create(key="home.title", defaults={"text": "保留自訂首頁文字"})
        placement_model = old.get_model("advertising", "AdPlacement")
        # TransactionTestCase 的 flush 不會重跑資料遷移；獨立建立舊 schema 的全部版位。
        for slot, name in placement_model._meta.get_field("slot").choices:
            placement_model.objects.get_or_create(slot=slot, defaults={"name": name})
        retained_placement = placement_model.objects.get(slot="home_banner")
        retained_placement.name = "保留廣告名稱"
        retained_placement.save()
        content_types = old.get_model("contenttypes", "ContentType")
        topic_type, _ = content_types.objects.get_or_create(app_label="community", model="topic")
        badge_type, _ = content_types.objects.get_or_create(app_label="achievements", model="achievement")
        permission_model = old.get_model("auth", "Permission")
        permissions = [permission_model.objects.create(content_type=kind, codename=code, name="舊功能權限") for kind, code in (
            (topic_type, "retirement_moderate_topic"), (badge_type, "retirement_award_badge"),
        )]
        group = old.get_model("auth", "Group").objects.create(name="仍保留的群組")
        group.permissions.add(*permissions)
        user.groups.add(group)
        user.user_permissions.add(*permissions)
        log = old.get_model("admin", "LogEntry").objects.create(
            user_id=user.pk, content_type=topic_type, object_id=str(topic.pk),
            object_repr="待移除主題的歷史稽核", action_flag=2, change_message="舊主持紀錄",
        )
        self.assertIn("community_board_moderators", retired_tables())

        current = self.upgrade()
        self.assertEqual(retired_tables(), [])
        stored_user = current.get_model("accounts", "User").objects.get(pk=user.pk)
        self.assertEqual((stored_user.username, stored_user.credits, stored_user.coins), (user.username, 120, 250))
        self.assertEqual(current.get_model("books", "Book").objects.get(pk=book.pk).title, book.title)
        stored_ledger = current.get_model("accounts", "CoinTransaction").objects.get(pk=ledger.pk)
        self.assertEqual((stored_ledger.action, stored_ledger.delta, stored_ledger.balance_after), (ledger.action, 250, 250))
        self.assertFalse(current.get_model("auth", "Permission").objects.filter(pk__in=[item.pk for item in permissions]).exists())
        self.assertEqual(stored_user.user_permissions.count(), 0)
        self.assertEqual(stored_user.groups.get(pk=group.pk).permissions.count(), 0)
        self.assertTrue(current.get_model("contenttypes", "ContentType").objects.filter(pk=topic_type.pk).exists())
        stored_log = current.get_model("admin", "LogEntry").objects.get(pk=log.pk)
        self.assertEqual((stored_log.content_type_id, stored_log.object_repr, stored_log.change_message),
                         (topic_type.pk, log.object_repr, log.change_message))
        self.assertFalse(current.get_model("core", "SiteText").objects.filter(key__startswith="community.").exists())
        self.assertFalse(current.get_model("core", "SiteText").objects.filter(key__startswith="achievements.").exists())
        self.assertFalse(current.get_model("core", "SiteText").objects.filter(key="nav.my_badges").exists())
        self.assertEqual(current.get_model("core", "SiteText").objects.get(key="home.title").text, "保留自訂首頁文字")
        self.assertEqual(current.get_model("advertising", "AdPlacement").objects.count(), 7)
        self.assertEqual(current.get_model("advertising", "AdPlacement").objects.get(pk=retained_placement.pk).name,
                         "保留廣告名稱")
        preference = current.get_model("books", "InboxPreference").objects.get(user_id=user.pk)
        self.assertFalse(preference.updates)
        self.assertNotIn("community", {field.name for field in preference._meta.fields})
        self.assertFalse(current.get_model("books", "InboxReceipt").objects.filter(kind="community").exists())
        self.assertTrue(current.get_model("books", "InboxReceipt").objects.filter(pk=retained_receipt.pk).exists())


class RetiredChapterCommentUpgradeTests(OldSchemaUpgradeMixin, TransactionTestCase):
    """從含章節留言的舊 schema 升級；只移除留言、檢舉、留言回執、權限與文案，作品、書評、其他收件匣來源與稽核保留。"""

    before = (
        ("books", "0030_style_samples"),
        ("core", "0078_footer_column_texts"),
        *PRE_COIN_PINS,
    )
    after = BEFORE_REVIEW_REMOVAL

    def test_upgrade_removes_comment_data_but_keeps_books_reviews_inbox_custom_text_and_audit(self):
        old = self.old_apps
        users = old.get_model("accounts", "User").objects
        author = users.create(username="comment-upgrade-author", birth_date="1990-01-01")
        reader = users.create(username="comment-upgrade-reader", birth_date="1990-01-01", coins=30)
        book = old.get_model("books", "Book").objects.create(owner_id=author.pk, title="留言退役後保留的作品", is_public=True)
        chapter = old.get_model("books", "Chapter").objects.create(book_id=book.pk, order=1, title="保留章節", content="保留正文")
        review = old.get_model("books", "BookReview").objects.create(book_id=book.pk, user_id=reader.pk, rating=5, body="保留書評")
        comments = old.get_model("books", "ChapterComment").objects
        parent = comments.create(chapter_id=chapter.pk, user_id=reader.pk, body="待移除留言", request_key=uuid4(), fingerprint="p")
        reply = comments.create(
            chapter_id=chapter.pk, user_id=author.pk, parent=parent, body="待移除回覆", request_key=uuid4(), fingerprint="r",
        )
        old.get_model("books", "ChapterCommentReport").objects.create(comment=reply, reporter_id=reader.pk, reason="待移除檢舉")
        receipts = old.get_model("books", "InboxReceipt").objects
        receipts.create(user_id=reader.pk, kind="comments", source_id=reply.pk)
        kept_receipt = receipts.create(user_id=author.pk, kind="reviews", source_id=review.pk)
        replacements = import_module("core.migrations.0079_remove_chapter_comment_texts").REPLACEMENTS
        texts = old.get_model("core", "SiteText").objects
        for key, (old_text, _) in replacements.items():
            texts.update_or_create(key=key, defaults={"text": old_text})
        customized = {"account.avatar_help": "站方自訂：頭像也會出現在留言旁", "home.title": "保留自訂首頁文字"}
        for key, text in {**customized, "comment.title": "站方自訂的留言標題", "inbox.comments": "章節留言或回覆"}.items():
            texts.update_or_create(key=key, defaults={"text": text})
        content_types = old.get_model("contenttypes", "ContentType").objects
        comment_type, _ = content_types.get_or_create(app_label="books", model="chaptercomment")
        report_type, _ = content_types.get_or_create(app_label="books", model="chaptercommentreport")
        permission_model = old.get_model("auth", "Permission")
        permissions = [permission_model.objects.get_or_create(
            content_type=kind, codename=code, defaults={"name": "舊留言權限"},
        )[0] for kind, code in ((comment_type, "moderate_chaptercomment"), (report_type, "view_chaptercommentreport"))]
        group = old.get_model("auth", "Group").objects.create(name="仍保留的留言主持群組")
        group.permissions.add(*permissions)
        author.groups.add(group)
        author.user_permissions.add(*permissions)
        log = old.get_model("admin", "LogEntry").objects.create(
            user_id=author.pk, content_type=comment_type, object_id=str(reply.pk),
            object_repr="待移除留言的歷史稽核", action_flag=2, change_message="舊主持紀錄",
        )
        self.assertTrue(COMMENT_TABLES <= set(connection.introspection.table_names()))

        current = self.upgrade()
        self.assertFalse(COMMENT_TABLES & set(connection.introspection.table_names()))
        self.assertEqual(current.get_model("books", "Book").objects.get(pk=book.pk).title, book.title)
        self.assertEqual(current.get_model("books", "Chapter").objects.get(pk=chapter.pk).content, "保留正文")
        self.assertEqual(current.get_model("books", "BookReview").objects.get(pk=review.pk).body, "保留書評")
        self.assertEqual(current.get_model("accounts", "User").objects.get(pk=reader.pk).coins, 30)
        stored_receipts = current.get_model("books", "InboxReceipt").objects
        self.assertFalse(stored_receipts.filter(kind="comments").exists())
        self.assertTrue(stored_receipts.filter(pk=kept_receipt.pk).exists())
        self.assertFalse(current.get_model("auth", "Permission").objects.filter(pk__in=[item.pk for item in permissions]).exists())
        stored_author = current.get_model("accounts", "User").objects.get(pk=author.pk)
        self.assertEqual(stored_author.user_permissions.count(), 0)
        self.assertEqual(stored_author.groups.get(pk=group.pk).permissions.count(), 0)
        self.assertTrue(current.get_model("contenttypes", "ContentType").objects.filter(pk=comment_type.pk).exists())
        stored_log = current.get_model("admin", "LogEntry").objects.get(pk=log.pk)
        self.assertEqual((stored_log.content_type_id, stored_log.object_repr, stored_log.change_message),
                         (comment_type.pk, log.object_repr, log.change_message))
        stored_texts = current.get_model("core", "SiteText").objects
        self.assertFalse(stored_texts.filter(Q(key__startswith="comment.") | Q(key="inbox.comments")).exists())
        for key, (_, new_text) in replacements.items():
            expected = customized.get(key, new_text)
            with self.subTest(key=key):
                self.assertEqual(stored_texts.get(key=key).text, expected)
        self.assertEqual(stored_texts.get(key="home.title").text, customized["home.title"])


REVIEW_MODELS = ("bookreview", "bookreviewreply", "bookreviewreport", "bookreviewsubmission", "inboxreceipt")
REVIEW_TABLES = {"books_" + name for name in REVIEW_MODELS}
# 只服務書評、互動來源或評分排行的文案鍵；`review.` 開頭的另以前綴比對。
REVIEW_TEXT_KEYS = (
    "inbox.replies", "inbox.reviews", "inbox.review_replies", "catalog.rating", "catalog.rating_count", "insights.reviews",
)


class RetiredBookReviewRuntimeTests(TestCase):
    """作品書評退役：舊網址與收件匣來源一律 404，頁面沒有書評或評分入口，模型、權限、文案、匯出與統計欄位都已移除。"""

    @classmethod
    def setUpTestData(cls):
        cls.author = get_user_model().objects.create_user(username="retired-review-author", birth_date="1990-01-01")
        cls.reader = get_user_model().objects.create_user(username="retired-review-reader", birth_date="1990-01-01")
        # 標題刻意不含「書評」：頁面檢查要抓的是功能殘留，不是測試資料。
        cls.book = Book.objects.create(owner=cls.author, title="功能退役後仍公開的作品", is_public=True)
        publish_chapters(Chapter.objects.create(
            book=cls.book, status=Chapter.Status.DONE, title="仍可閱讀的章節", content="保留的公開正文。",
        ))

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_old_review_routes_and_inbox_sources_are_404_for_visitors_readers_and_authors(self):
        base = f"/books/{self.book.pk}/reviews/"
        paths = (base, base + "save/", base + "delete/", *(f"{base}1/{action}/" for action in ("reply", "report", "replies")))
        for user in (None, self.reader, self.author):
            if user is not None:
                self.client.force_login(user)
            for path in paths:
                with self.subTest(user=getattr(user, "username", "visitor"), path=path):
                    self.assertEqual(self.client.get(path).status_code, 404)
                    self.assertEqual(self.client.post(path, {"rating": 5, "body": "不接受書評寫入"}).status_code, 404)
            if user is not None:
                for kind in ("reviews", "review_replies"):
                    with self.subTest(user=user.username, kind=kind):
                        self.assertEqual(self.client.post(reverse("books:inbox_open", args=[kind, 1])).status_code, 404)

    def test_public_and_member_pages_have_no_review_or_rating_entry(self):
        public = [
            reverse("books:book_detail", args=[self.book.pk]), reverse("books:reader_chapter", args=[self.book.pk, 1]),
            reverse("books:shelf"), reverse("books:author_detail", args=[self.author.pk]),
        ]
        member = [
            reverse("books:home"), reverse("books:inbox"), reverse("accounts:account"),
            reverse("accounts:deactivate"),
        ]
        for user, urls in ((None, public), (self.author, public + member)):
            if user is not None:
                self.client.force_login(user)
            for url in urls:
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200, url)
                for fragment in ("/reviews/", "css/review.css", "書評", "評分", 'value="rating"', 'name="replies"'):
                    with self.subTest(user=getattr(user, "username", "visitor"), url=url, fragment=fragment):
                        self.assertNotContains(response, fragment)

    def test_removed_rating_sort_falls_back_to_the_default_shelf_order(self):
        self.assertNotIn("rating", SORTS)
        shelf = self.client.get(reverse("books:shelf"), {"sort": "rating"})
        self.assertEqual((shelf.status_code, shelf.context["current_sort"]), (200, "updated"))
        self.assertEqual([book.pk for book in shelf.context["books"]], [self.book.pk])

    def test_models_tables_permissions_texts_inbox_and_export_drop_reviews(self):
        for name in ("BookReview", "BookReviewReply", "BookReviewReport", "BookReviewSubmission", "InboxReceipt"):
            with self.subTest(model=name), self.assertRaises(LookupError):
                apps.get_model("books", name)
        self.assertFalse(REVIEW_TABLES & set(connection.introspection.table_names()))
        self.assertFalse(Permission.objects.filter(
            content_type__app_label="books", content_type__model__in=REVIEW_MODELS,
        ).exists())
        self.assertEqual(KINDS, {"updates"})
        self.assertNotIn("replies", {field.name for field in InboxPreference._meta.fields})
        self.assertFalse(SiteText.objects.filter(Q(key__startswith="review.") | Q(key__in=REVIEW_TEXT_KEYS)).exists())
        self.assertNotIn("reviews", account_export(self.reader))


class RetiredBookReviewUpgradeTests(OldSchemaUpgradeMixin, TransactionTestCase):
    """從含書評的舊 schema 升級；只移除書評、回覆、檢舉、送出收據、互動回執與偏好、權限與文案，作品、收藏、更新偏好、帳本與稽核保留。"""

    before = BEFORE_REVIEW_REMOVAL
    after = BEFORE_RANKING_REMOVAL

    def test_upgrade_removes_review_data_but_keeps_books_bookmarks_preferences_custom_text_and_audit(self):
        old = self.old_apps
        users = old.get_model("accounts", "User").objects
        author = users.create(username="review-upgrade-author", birth_date="1990-01-01")
        reader = users.create(username="review-upgrade-reader", birth_date="1990-01-01", coins=40)
        book = old.get_model("books", "Book").objects.create(owner_id=author.pk, title="書評退役後保留的作品", is_public=True)
        chapter = old.get_model("books", "Chapter").objects.create(book_id=book.pk, order=1, title="保留章節", content="保留正文")
        bookmark = old.get_model("books", "BookBookmark").objects.create(user_id=reader.pk, book_id=book.pk)
        review = old.get_model("books", "BookReview").objects.create(book_id=book.pk, user_id=reader.pk, rating=4, body="待移除書評")
        old.get_model("books", "BookReviewSubmission").objects.create(
            user_id=reader.pk, review=review, request_key=uuid4(), fingerprint="s",
        )
        reply = old.get_model("books", "BookReviewReply").objects.create(
            review=review, user_id=author.pk, body="待移除回覆", request_key=uuid4(), fingerprint="r",
        )
        old.get_model("books", "BookReviewReport").objects.create(review=review, reporter_id=author.pk, reason="待移除檢舉")
        receipts = old.get_model("books", "InboxReceipt").objects
        receipts.create(user_id=author.pk, kind="reviews", source_id=review.pk)
        receipts.create(user_id=reader.pk, kind="review_replies", source_id=reply.pk)
        old.get_model("books", "InboxPreference").objects.create(
            user_id=reader.pk, updates=False, replies=False, email_digest=True,
        )
        replacements = import_module("core.migrations.0080_remove_book_review_texts").REPLACEMENTS
        texts = old.get_model("core", "SiteText").objects
        for key, (old_text, _) in replacements.items():
            texts.update_or_create(key=key, defaults={"text": old_text})
        customized = {"catalog.rankings_note": "站方自訂：排行說明仍提到評分", "home.title": "保留自訂首頁文字"}
        removed = {key: "待移除的書評文案" for key in ("review.title", "review.conflict_current", *REVIEW_TEXT_KEYS)}
        for key, text in {**customized, **removed}.items():
            texts.update_or_create(key=key, defaults={"text": text})
        content_types = old.get_model("contenttypes", "ContentType").objects
        review_type, _ = content_types.get_or_create(app_label="books", model="bookreview")
        receipt_type, _ = content_types.get_or_create(app_label="books", model="inboxreceipt")
        permission_model = old.get_model("auth", "Permission")
        permissions = [permission_model.objects.get_or_create(
            content_type=kind, codename=code, defaults={"name": "舊書評權限"},
        )[0] for kind, code in ((review_type, "moderate_bookreview"), (receipt_type, "view_inboxreceipt"))]
        group = old.get_model("auth", "Group").objects.create(name="仍保留的書評主持群組")
        group.permissions.add(*permissions)
        author.groups.add(group)
        author.user_permissions.add(*permissions)
        log = old.get_model("admin", "LogEntry").objects.create(
            user_id=author.pk, content_type=review_type, object_id=str(review.pk),
            object_repr="待移除書評的歷史稽核", action_flag=2, change_message="作品書評主持：hidden",
        )
        activity = old.get_model("audit", "ActivityLog").objects.create(
            actor_id=author.pk, category="system", action="books.review_hidden", description="作品書評操作：hidden",
            target_type="books.bookreview", target_id=str(review.pk),
        )
        self.assertTrue(REVIEW_TABLES <= set(connection.introspection.table_names()))

        current = self.upgrade()
        self.assertFalse(REVIEW_TABLES & set(connection.introspection.table_names()))
        self.assertEqual(current.get_model("books", "Book").objects.get(pk=book.pk).title, book.title)
        self.assertEqual(current.get_model("books", "Chapter").objects.get(pk=chapter.pk).content, "保留正文")
        self.assertTrue(current.get_model("books", "BookBookmark").objects.filter(pk=bookmark.pk).exists())
        self.assertEqual(current.get_model("accounts", "User").objects.get(pk=reader.pk).coins, 40)
        preference = current.get_model("books", "InboxPreference").objects.get(user_id=reader.pk)
        self.assertEqual((preference.updates, preference.email_digest), (False, True))
        self.assertNotIn("replies", {field.name for field in preference._meta.fields})
        self.assertFalse(current.get_model("auth", "Permission").objects.filter(pk__in=[item.pk for item in permissions]).exists())
        stored_author = current.get_model("accounts", "User").objects.get(pk=author.pk)
        self.assertEqual(stored_author.user_permissions.count(), 0)
        self.assertEqual(stored_author.groups.get(pk=group.pk).permissions.count(), 0)
        self.assertEqual(current.get_model("contenttypes", "ContentType").objects.filter(
            pk__in=[review_type.pk, receipt_type.pk],
        ).count(), 2)
        stored_log = current.get_model("admin", "LogEntry").objects.get(pk=log.pk)
        self.assertEqual((stored_log.content_type_id, stored_log.object_repr, stored_log.change_message),
                         (review_type.pk, log.object_repr, log.change_message))
        stored_activity = current.get_model("audit", "ActivityLog").objects.get(pk=activity.pk)
        self.assertEqual((stored_activity.action, stored_activity.target_id), (activity.action, str(review.pk)))
        stored_texts = current.get_model("core", "SiteText").objects
        self.assertFalse(stored_texts.filter(Q(key__startswith="review.") | Q(key__in=REVIEW_TEXT_KEYS)).exists())
        for key, (_, new_text) in replacements.items():
            with self.subTest(key=key):
                self.assertEqual(stored_texts.get(key=key).text, customized.get(key, new_text))
        self.assertEqual(stored_texts.get(key="home.title").text, customized["home.title"])


# 只服務作品排行榜、書櫃「收藏排行」排序與作品卡收藏數的文案。
RANKING_TEXT_KEYS = (
    "catalog.popular", "catalog.rankings_title", "catalog.rankings_note", "catalog.rankings_period_note",
    "catalog.period", "catalog.period_all", "catalog.period_week", "catalog.period_month",
    "catalog.bookmark_count", "catalog.rankings_empty",
)
# 只有已退役的留言與書評表單用過的編輯文案。
ORPHANED_EDITING_TEXT_KEYS = ("editing.request_key_renewed", "editing.conflict_existing_link")


class RetiredRankingRuntimeTests(TestCase):
    """作品排行榜退役：舊網址回 404 也不再是返回來源，頁面沒有排行入口、收藏排序或收藏數，文案已移除，收藏不再讓首頁快取失效。"""

    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.author = users.create_user(username="retired-ranking-author", birth_date="1990-01-01")
        cls.reader = users.create_user(username="retired-ranking-reader", birth_date="1990-01-01")
        cls.older = Book.objects.create(owner=cls.author, title="較早更新的公開作品", is_public=True)
        publish_chapters(Chapter.objects.create(
            book=cls.older, status=Chapter.Status.DONE, title="第一章", content="保留的公開正文。",
        ))
        cls.newer = Book.objects.create(owner=cls.author, title="最近更新的公開作品", is_public=True)
        publish_chapters(Chapter.objects.create(
            book=cls.newer, status=Chapter.Status.DONE, title="第一章", content="另一部的公開正文。",
        ))
        # 較早的作品收藏較多：若仍依收藏排序，順序會和最近更新相反。
        BookBookmark.objects.create(user=cls.reader, book=cls.older)
        BookBookmark.objects.create(user=cls.author, book=cls.older)

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_old_rankings_route_is_404_and_no_longer_a_return_origin(self):
        with self.assertRaises(NoReverseMatch):
            reverse("books:rankings")
        paths = ("/books/rankings/", "/books/rankings/?period=week", "/books/rankings/?sort=popular&page=2")
        for user in (None, self.reader):
            if user is not None:
                self.client.force_login(user)
            for path in paths:
                with self.subTest(user=getattr(user, "username", "visitor"), path=path):
                    self.assertEqual(self.client.get(path).status_code, 404)
                    self.assertEqual(self.client.post(path).status_code, 404)
        source = "/books/rankings/?period=month"
        self.assertEqual(reader_return_url(source), "")
        reader = self.client.get(reverse("books:reader", args=[self.newer.pk]), {"return_to": source})
        self.assertEqual((reader.status_code, reader.context["reader_return_url"]), (200, ""))

    def test_pages_have_no_ranking_entry_popular_sort_or_bookmark_counts(self):
        public = [
            reverse("books:home"), reverse("books:shelf"), reverse("books:shelf") + "?sort=popular",
            reverse("books:book_detail", args=[self.older.pk]), reverse("books:reader", args=[self.older.pk]),
            reverse("books:author_detail", args=[self.author.pk]),
        ]
        member = [reverse("books:home"), reverse("books:reading_library"), reverse("accounts:account")]
        for user, urls in ((None, public), (self.reader, member)):
            if user is not None:
                self.client.force_login(user)
            for url in urls:
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200, url)
                for fragment in ("/books/rankings/", "排行", 'value="popular"', "catalog-ranking", "catalog-card-metrics", "次收藏"):
                    with self.subTest(user=getattr(user, "username", "visitor"), url=url, fragment=fragment):
                        self.assertNotContains(response, fragment)

    def test_popular_sort_falls_back_to_latest_updates_without_bookmark_counts(self):
        self.assertNotIn("popular", SORTS)
        shelf = self.client.get(reverse("books:shelf"), {"sort": "popular"})
        self.assertEqual((shelf.status_code, shelf.context["current_sort"]), (200, "updated"))
        books = list(shelf.context["books"])
        self.assertEqual([book.pk for book in books], [self.newer.pk, self.older.pk])
        self.assertFalse(any(hasattr(book, "catalog_bookmark_count") for book in books))
        self.assertNotIn("show_catalog_metrics", shelf.context)

    def test_bookmarks_no_longer_invalidate_cached_home_collections(self):
        version = catalog_version()
        BookBookmark.objects.create(user=self.reader, book=self.newer)
        BookBookmark.objects.filter(user=self.reader, book=self.older).delete()
        self.assertEqual(catalog_version(), version)

    def test_ranking_and_orphaned_editing_texts_are_gone_from_defaults_and_database(self):
        removed = RANKING_TEXT_KEYS + ORPHANED_EDITING_TEXT_KEYS
        self.assertFalse(set(removed) & DEFAULT_SITE_TEXTS.keys())
        self.assertFalse(SiteText.objects.filter(key__in=removed).exists())

    def test_text_cleanup_removes_customized_ranking_rows_but_keeps_other_texts(self):
        migration = import_module("core.migrations.0081_remove_ranking_texts")
        self.assertEqual(set(migration.REMOVED_KEYS), set(RANKING_TEXT_KEYS + ORPHANED_EDITING_TEXT_KEYS))
        removed = {"catalog.rankings_title": "站方自訂的排行榜標題", "editing.request_key_renewed": "站方自訂的換發說明"}
        kept = {"catalog.tags_title": "站方自訂的標籤標題", "home.title": "保留自訂首頁文字"}
        for key, text in {**removed, **kept}.items():
            SiteText.objects.update_or_create(key=key, defaults={"text": text})
        migration.remove_texts(apps, SimpleNamespace(connection=connection))
        migration.remove_texts(apps, SimpleNamespace(connection=connection))
        self.assertFalse(SiteText.objects.filter(key__in=removed).exists())
        for key, text in kept.items():
            with self.subTest(key=key):
                self.assertEqual(SiteText.objects.get(key=key).text, text)


# 只服務作品經營頁的閱讀統計資料表。
READ_STAT_TABLES = {"books_chapterreaddaily", "books_chapterreadvisit"}
# 0073 在新資料庫上仍會讀取 core.insight_defaults 的這幾則文案。
FROZEN_INSIGHT_SEED_KEYS = {
    "insights.views_7d", "insights.views_30d", "insights.readers_30d", "insights.chapter_reads", "insights.chapter",
    "insights.views", "insights.unique_readers", "insights.read_definition", "insights.no_reads",
}


class RetiredAuthorInsightRuntimeTests(TestCase):
    """作品經營退役：/my/insights/ 回 404，選單與我的書櫃沒有入口，閱讀頁不再寫入閱讀統計，資料表、指令與文案都已移除。"""

    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.author = users.create_user(username="retired-insight-author", birth_date="1990-01-01")
        cls.reader = users.create_user(username="retired-insight-reader", birth_date="1990-01-01")
        cls.book = Book.objects.create(owner=cls.author, title="統計退役後仍公開的作品", is_public=True)
        publish_chapters(Chapter.objects.create(
            book=cls.book, status=Chapter.Status.DONE, title="第一章", content="保留的公開正文。",
        ))

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_insights_route_is_404_for_visitors_and_authors(self):
        with self.assertRaises(NoReverseMatch):
            reverse("books:author_insights")
        for user in (None, self.author):
            if user is not None:
                self.client.force_login(user)
            for method in ("get", "post"):
                with self.subTest(user=getattr(user, "username", "visitor"), method=method):
                    self.assertEqual(getattr(self.client, method)("/my/insights/").status_code, 404)

    def test_member_pages_have_no_insight_entry(self):
        self.client.force_login(self.author)
        for name in ("books:home", "books:my_books", "books:reading_library", "accounts:account"):
            response = self.client.get(reverse(name))
            self.assertEqual(response.status_code, 200, name)
            for fragment in ("/my/insights/", "作品經營", "css/insights.css"):
                with self.subTest(page=name, fragment=fragment):
                    self.assertNotContains(response, fragment)

    def test_reading_records_no_statistics_and_the_stat_tables_and_command_are_gone(self):
        self.client.force_login(self.reader)
        response = self.client.get(reverse("books:reader_chapter", args=[self.book.pk, 1]))
        self.assertContains(response, "保留的公開正文。")
        for name in ("ChapterReadDaily", "ChapterReadVisit"):
            with self.subTest(model=name), self.assertRaises(LookupError):
                apps.get_model("books", name)
        self.assertFalse(READ_STAT_TABLES & set(connection.introspection.table_names()))
        self.assertFalse(Permission.objects.filter(
            content_type__app_label="books", content_type__model__in=("chapterreaddaily", "chapterreadvisit"),
        ).exists())
        self.assertNotIn("purge_read_visits", get_commands())

    def test_insight_texts_are_gone_but_old_migrations_keep_their_frozen_seed_copy(self):
        self.assertFalse(SiteText.objects.filter(key__startswith="insights.").exists())
        self.assertFalse([key for key in DEFAULT_SITE_TEXTS if key.startswith("insights.")])
        frozen = import_module("core.insight_defaults").INSIGHT_SITE_TEXTS
        self.assertEqual(set(frozen), FROZEN_INSIGHT_SEED_KEYS)


# 綠界公開測試特店；只用來簽出模擬的付款通知，不連線。
ECPAY_TEST_KEY, ECPAY_TEST_IV, ECPAY_TEST_MERCHANT = "pwFHCqoQZGmho4w6", "EkRm7iFT261dpevs", "3002607"
ECPAY_TEST_SETTINGS = {
    "ECPAY_ENABLED": True,
    "ECPAY_ENVIRONMENT": "stage",
    "ECPAY_MERCHANT_ID": ECPAY_TEST_MERCHANT,
    "ECPAY_HASH_KEY": ECPAY_TEST_KEY,
    "ECPAY_HASH_IV": ECPAY_TEST_IV,
    "ECPAY_CALLBACK_BASE_URL": "https://pay.example.test",
    "ECPAY_CHOOSE_PAYMENT": "Credit",
    "ECPAY_ACCEPT_SIMULATED_PAYMENTS": True,
    "CACHES": {
        "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"},
        "payments": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "retired-coin-tests"},
    },
}
COIN_TABLES = {
    "accounts_cointransaction", "books_chapterpurchase",
    "shop_product", "shop_productcodesequence", "shop_cartitem", "shop_order", "shop_orderitem",
}
REMOVED_COIN_MODELS = (
    ("accounts", "CoinTransaction"), ("books", "ChapterPurchase"), ("shop", "Product"),
    ("shop", "ProductCodeSequence"), ("shop", "CartItem"), ("shop", "Order"), ("shop", "OrderItem"),
)
REMOVED_COIN_FIELDS = (
    ("accounts", "User", "coins"), ("accounts", "SupportPack", "price_coins"),
    ("accounts", "SupportPackPurchase", "price_coins_snapshot"), ("accounts", "SupportPackPurchase", "coins_balance_after"),
    ("accounts", "SupportPackPurchase", "coin_transaction"), ("payments", "PaymentOrder", "coins"),
    ("payments", "PaymentOrder", "coins_per_twd"), ("payments", "PaymentOrder", "coin_transaction"),
    ("books", "Book", "chapter_price_coins"), ("books", "Chapter", "is_paid"),
    ("core", "SiteConfiguration", "coins_per_twd"), ("core", "SiteConfiguration", "chapter_tax_percent"),
)


def ecpay_notice(order, **overrides):
    """一份已簽章的綠界付款成功通知。"""
    from payments import ecpay

    fields = {
        "MerchantID": order.merchant_id, "MerchantTradeNo": order.merchant_trade_no, "PaymentDate": "2026/11/23 16:20:05",
        "PaymentType": "Credit_CreditCard", "PaymentTypeChargeFee": "3", "RtnCode": "1", "RtnMsg": "交易成功",
        "SimulatePaid": "0", "StoreID": "", "TradeAmt": str(order.amount_twd), "TradeDate": "2026/11/23 16:19:40",
        "TradeNo": "2611231619401234", "CustomField1": "", "CustomField2": "", "CustomField3": "", "CustomField4": "",
        **overrides,
    }
    fields["CheckMacValue"] = ecpay.check_mac_value(fields, ECPAY_TEST_KEY, ECPAY_TEST_IV)
    return fields


@override_settings(**ECPAY_TEST_SETTINGS)
class RetiredCoinRuntimeTests(TestCase):
    """金幣、金幣兌換與付費章節退役：舊網址回 404，頁面沒有金幣、兌換或付費入口，章節全部完整公開；
    credit 只能用現金購買禮包取得，付款確認後才入帳，舊的金幣儲值單只留作對帳。"""

    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.author = users.create_user(username="retired-coin-author", birth_date="1990-01-01")
        cls.reader = users.create_user(username="retired-coin-reader", birth_date="1990-01-01", credits=20)
        # 標題刻意不含「金幣」：頁面檢查要抓的是功能殘留，不是測試資料。
        cls.book = Book.objects.create(owner=cls.author, title="退役後全部公開的作品", is_public=True)
        cls.first = publish_chapters(Chapter.objects.create(
            book=cls.book, order=1, status=Chapter.Status.DONE, title="第一章", content="第一章的公開正文。",
        ))
        cls.second = publish_chapters(Chapter.objects.create(
            book=cls.book, order=2, status=Chapter.Status.DONE, title="第二章", content="第二章完整正文，從頭到尾都公開。",
        ))
        from accounts.models import SupportPack

        cls.paid_pack = SupportPack.objects.create(name="現金禮包", credits=1500, price_twd=350)
        cls.free_pack = SupportPack.objects.create(name="免費體驗禮包", credits=100, price_twd=0)

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_coin_exchange_and_paid_chapter_routes_are_404(self):
        for name, args in (("payments:coins", []), ("shop:products", []), ("shop:cart", []), ("shop:orders", []),
                           ("books:buy_chapter", [self.book.pk, self.second.pk]), ("api:book_revenue", [self.book.pk])):
            with self.subTest(name=name), self.assertRaises(NoReverseMatch):
                reverse(name, args=args)
        paths = (
            "/my/coins/", "/exchange/", "/my/exchange/cart/", "/my/exchange/cart/items/", "/my/exchange/cart/items/1/",
            "/my/exchange/orders/", "/my/exchange/orders/EX0001/", f"/books/{self.book.pk}/chapters/{self.second.pk}/purchase/",
        )
        for user in (None, self.reader):
            if user is not None:
                self.client.force_login(user)
            for path in paths:
                with self.subTest(user=getattr(user, "username", "visitor"), path=path):
                    self.assertEqual(self.client.get(path).status_code, 404)
                    self.assertEqual(self.client.post(path, {"quantity": 1}).status_code, 404)
        self.client.force_login(self.author)
        response = self.client.patch(f"/api/books/{self.book.pk}/revenue/", data="{}", content_type="application/json")
        self.assertEqual(response.status_code, 404)

    def test_pages_have_no_coin_exchange_or_paid_chapter_entry(self):
        public = [
            reverse("books:home"), reverse("books:shelf"), reverse("books:shelf") + "?price=paid",
            reverse("books:book_detail", args=[self.book.pk]), reverse("books:reader_chapter", args=[self.book.pk, 2]),
            reverse("books:author_detail", args=[self.author.pk]),
        ]
        member = [
            reverse("books:home"), reverse("accounts:account"), reverse("books:reading_library"),
            reverse("books:my_books"), reverse("books:support_packs"),
        ]
        studio = [reverse("books:studio", args=[self.book.pk])]
        fragments = (
            "金幣", "兌換", "/my/coins/", "/exchange/", "data-coin-balance", "試閱", "/purchase/", "reading-paywall",
            'name="price"', "css/shop.css", "js/shop-cart.js", "js/revenue.js", "?tab=revenue",
        )
        for user, urls in ((None, public), (self.reader, member), (self.author, studio)):
            if user is not None:
                self.client.force_login(user)
            for url in urls:
                response = self.client.get(url, follow=True)
                self.assertEqual(response.status_code, 200, url)
                for fragment in fragments:
                    with self.subTest(user=getattr(user, "username", "visitor"), url=url, fragment=fragment):
                        self.assertNotContains(response, fragment)

    def test_every_published_chapter_is_fully_readable_and_the_price_filter_is_gone(self):
        response = self.client.get(reverse("books:reader_chapter", args=[self.book.pk, 2]))
        self.assertContains(response, "第二章完整正文，從頭到尾都公開。")
        self.assertNotContains(response, "data-reading-locked")
        self.assertNotIn("paywall", response.context)
        default = self.client.get(reverse("books:shelf"))
        filtered = self.client.get(reverse("books:shelf"), {"price": "paid"})
        self.assertNotIn("current_price", filtered.context)
        self.assertEqual([book.pk for book in filtered.context["books"]], [book.pk for book in default.context["books"]])

    def test_paid_pack_creates_a_cash_order_and_grants_credits_once_after_payment(self):
        from accounts.models import SupportPackPurchase
        from payments.models import PaymentOrder

        self.client.force_login(self.reader)
        response = self.client.post(reverse("books:buy_support_pack"), {"pack": self.paid_pack.pk, "request_key": str(uuid4())})
        self.assertEqual(response.status_code, 200)
        order = PaymentOrder.objects.get(user=self.reader)
        self.assertEqual(
            (order.kind, order.status, order.amount_twd, order.credits, order.support_pack_id),
            (PaymentOrder.Kind.SUPPORT_PACK, PaymentOrder.Status.PENDING, 350, 1500, self.paid_pack.pk),
        )
        self.assertContains(response, order.merchant_trade_no)
        self.assertContains(response, 'name="TotalAmount" value="350"')
        self.reader.refresh_from_db()
        self.assertEqual(self.reader.credits, 20)
        notification = reverse("payments:ecpay_notification")
        for _ in range(2):
            reply = self.client.post(notification, ecpay_notice(order))
            self.assertEqual(reply.content, b"1|OK")
        order.refresh_from_db()
        self.reader.refresh_from_db()
        self.assertEqual((order.status, self.reader.credits), (PaymentOrder.Status.PAID, 1520))
        purchase = SupportPackPurchase.objects.get(user=self.reader)
        self.assertEqual((purchase.credits_granted, purchase.price_twd_snapshot), (1500, 350))

    def test_free_pack_is_claimed_directly_without_a_payment_order(self):
        from payments.models import PaymentOrder

        self.client.force_login(self.reader)
        response = self.client.post(reverse("books:buy_support_pack"), {"pack": self.free_pack.pk, "request_key": str(uuid4())})
        self.assertEqual(response.status_code, 302)
        self.reader.refresh_from_db()
        self.assertEqual(self.reader.credits, 120)
        self.assertFalse(PaymentOrder.objects.filter(user=self.reader).exists())

    def test_old_coin_topup_order_stays_as_a_record_and_a_late_payment_needs_manual_review(self):
        from payments.models import PaymentOrder

        order = PaymentOrder.objects.create(
            user=self.reader, kind=PaymentOrder.Kind.COIN_TOPUP, amount_twd=100,
            environment="stage", merchant_id=ECPAY_TEST_MERCHANT,
        )
        reply = self.client.post(reverse("payments:ecpay_notification"), ecpay_notice(order))
        self.assertEqual(reply.content, b"1|OK")
        order.refresh_from_db()
        self.reader.refresh_from_db()
        self.assertEqual((order.status, order.failure_code, self.reader.credits), (
            PaymentOrder.Status.NEEDS_REVIEW, "coin_topup_retired", 20,
        ))
        self.client.force_login(self.reader)
        page = self.client.get(reverse("payments:order", args=[order.merchant_trade_no]))
        self.assertContains(page, order.merchant_trade_no)
        self.assertNotContains(page, "金幣")

    def test_models_fields_permissions_settings_texts_and_export_drop_coins(self):
        from django.core.exceptions import FieldDoesNotExist

        for app_label, name in REMOVED_COIN_MODELS:
            with self.subTest(model=name), self.assertRaises(LookupError):
                apps.get_model(app_label, name)
        self.assertEqual(list(apps.get_app_config("shop").get_models()), [])
        self.assertFalse(COIN_TABLES & set(connection.introspection.table_names()))
        self.assertFalse(Permission.objects.filter(
            Q(content_type__app_label="shop") | Q(content_type__model__in=("cointransaction", "chapterpurchase")),
        ).exists())
        for app_label, model, field in REMOVED_COIN_FIELDS:
            with self.subTest(field=f"{model}.{field}"), self.assertRaises(FieldDoesNotExist):
                apps.get_model(app_label, model)._meta.get_field(field)
        self.assertEqual(apps.get_model("accounts", "SupportPack")._meta.get_field("price_twd").name, "price_twd")
        removed_prefixes = ("coin.", "shop.", "revenue.", "insights.")
        self.assertFalse([key for key in DEFAULT_SITE_TEXTS if key.startswith(removed_prefixes)])
        self.assertFalse(SiteText.objects.filter(
            Q(key__startswith="coin.") | Q(key__startswith="shop.") | Q(key__startswith="revenue."),
        ).exists())
        for word in ("金幣", "兌換"):
            with self.subTest(word=word):
                self.assertFalse([key for key, (_, text) in DEFAULT_SITE_TEXTS.items() if word in text])
                self.assertFalse(SiteText.objects.filter(text__contains=word).exists())
        exported = account_export(self.reader)
        for key in ("coins", "coin_transactions", "exchange_orders", "chapter_purchases"):
            with self.subTest(export_key=key):
                self.assertNotIn(key, exported)


class RetiredCoinUpgradeTests(OldSchemaUpgradeMixin, TransactionTestCase):
    """從含金幣、兌換、付費章節與閱讀統計的舊 schema 升級：金幣與這些功能的資料全數移除；
    現金付款單、credit 與禮包購買紀錄、作品正文、自訂文案與稽核保留，禮包售價依當時比例換回新台幣。"""

    before = BEFORE_COIN_REMOVAL

    def test_upgrade_removes_coin_data_but_keeps_cash_orders_credits_books_custom_text_and_audit(self):
        old = self.old_apps
        now = timezone.now()
        users = old.get_model("accounts", "User").objects
        author = users.create(username="coin-upgrade-author", birth_date="1990-01-01", coins=90, credits=10)
        reader = users.create(username="coin-upgrade-reader", birth_date="1990-01-01", coins=149, credits=2700)
        configs = old.get_model("core", "SiteConfiguration").objects
        config = configs.order_by("pk").first() or configs.create()
        config.coins_per_twd, config.chapter_tax_percent = Decimal("2.0000"), Decimal("10.00")
        config.save()

        packs = old.get_model("accounts", "SupportPack").objects
        coin_pack = packs.create(code="SP-900001", name="舊金幣禮包", credits=1500, price_coins=351)
        cash_pack = packs.create(code="SP-900002", name="舊現金禮包", credits=1000, price_coins=300)
        free_pack = packs.create(code="SP-900003", name="舊免費禮包", credits=100, price_coins=0)
        coin_ledger = old.get_model("accounts", "CoinTransaction").objects
        credits = old.get_model("accounts", "CreditTransaction").objects
        purchases = old.get_model("accounts", "SupportPackPurchase").objects
        topup_ledger = coin_ledger.create(user_id=reader.pk, action="舊金幣儲值", delta=500, balance_after=500)
        spend_ledger = coin_ledger.create(user_id=reader.pk, action="購買禮包", delta=-351, balance_after=149)
        coin_purchase = purchases.create(
            user_id=reader.pk, support_pack=coin_pack, purchase_sequence=1, period_key="lifetime", period_started_at=now,
            purchased_at=now, support_pack_name=coin_pack.name, credits_granted=1500, price_coins_snapshot=351,
            coins_balance_after=149, coin_transaction=spend_ledger, balance_after=1700,
            transaction=credits.create(user_id=reader.pk, action="購買禮包", delta=1500),
        )
        cash_purchase = purchases.create(
            user_id=reader.pk, support_pack=cash_pack, purchase_sequence=1, period_key="lifetime", period_started_at=now,
            purchased_at=now, support_pack_name=cash_pack.name, credits_granted=1000, price_twd_snapshot=300,
            balance_after=2700, transaction=credits.create(user_id=reader.pk, action="購買現金禮包", delta=1000),
        )
        orders = old.get_model("payments", "PaymentOrder").objects
        order_fields = {"user_id": reader.pk, "environment": "stage", "merchant_id": "3002607"}
        paid_topup = orders.create(
            merchant_trade_no="TX261123000000PAID", kind="coin_topup", amount_twd=250, coins=500,
            coins_per_twd=Decimal("2.0000"), status="paid", ecpay_trade_no="2611231619400001", paid_at=now,
            coin_transaction=topup_ledger, **order_fields,
        )
        open_topup = orders.create(
            merchant_trade_no="TX261123000000OPEN", kind="coin_topup", amount_twd=100, coins=200,
            coins_per_twd=Decimal("2.0000"), **order_fields,
        )
        cash_order = orders.create(
            merchant_trade_no="TX261123000000PACK", kind="support_pack", support_pack=cash_pack,
            support_pack_name=cash_pack.name, credits=1000, amount_twd=300, status="paid", paid_at=now,
            purchase=cash_purchase, **order_fields,
        )

        product = old.get_model("shop", "Product").objects.create(code="PD-900001", name="舊兌換商品", price_coins=100)
        old.get_model("shop", "CartItem").objects.create(user_id=reader.pk, product=product, quantity=1)
        exchange = old.get_model("shop", "Order").objects.create(
            order_no="EX-900001", user_id=reader.pk, status="pending", total_coins=100, item_count=1,
            coin_transaction=coin_ledger.create(user_id=reader.pk, action="兌換商品", delta=-100, balance_after=49),
        )
        old.get_model("shop", "OrderItem").objects.create(
            order=exchange, product=product, product_code=product.code, product_name=product.name,
            unit_price_coins=100, quantity=1, subtotal_coins=100,
        )

        book = old.get_model("books", "Book").objects.create(
            owner_id=author.pk, title="金幣退役後保留的作品", is_public=True, chapter_price_coins=20,
        )
        chapter = old.get_model("books", "Chapter").objects.create(
            book_id=book.pk, order=1, title="曾經收費的章節", content="保留正文", is_paid=True,
        )
        old.get_model("books", "ChapterPurchase").objects.create(
            reader_id=reader.pk, author_id=author.pk, chapter_id=chapter.pk, book_id=book.pk, book_title=book.title,
            chapter_title=chapter.title, chapter_order=1, price_coins=20, tax_percent=Decimal("10.00"), tax_coins=2,
            author_coins=18,
            reader_transaction=coin_ledger.create(user_id=reader.pk, action="購買章節", delta=-20, balance_after=129),
            author_transaction=coin_ledger.create(user_id=author.pk, action="章節收益", delta=18, balance_after=90),
        )
        old.get_model("books", "ChapterReadDaily").objects.create(book_id=book.pk, chapter_id=chapter.pk, date=now.date(), views=3, readers=2)
        old.get_model("books", "ChapterReadVisit").objects.create(chapter_id=chapter.pk, date=now.date(), fingerprint="f" * 32)

        replacements = import_module("core.migrations.0082_remove_coins_and_insights").REPLACEMENTS
        texts = old.get_model("core", "SiteText").objects
        for key, (old_text, _) in replacements.items():
            texts.update_or_create(key=key, defaults={"text": old_text})
        texts.filter(key="footer.col_wallet").update(description="頁尾：金幣與 credit 欄標題")
        customized = {"account.lifecycle_note": "站方自訂：仍提到金幣的帳號說明", "home.title": "保留自訂首頁文字"}
        removed = {key: "待移除的文案" for key in (
            "coin.balance", "shop.title", "revenue.title", "insights.title", "nav.exchange", "discovery.paid",
            "catalog.chapter_price", "task_return.reader_paid",
        )}
        for key, text in {**customized, **removed}.items():
            texts.update_or_create(key=key, defaults={"text": text})

        content_types = old.get_model("contenttypes", "ContentType").objects
        removed_types = [content_types.get_or_create(app_label=app, model=model)[0] for app, model in (
            ("accounts", "cointransaction"), ("books", "chapterpurchase"), ("books", "chapterreaddaily"), ("shop", "product"),
        )]
        permission_model = old.get_model("auth", "Permission")
        permissions = [permission_model.objects.get_or_create(
            content_type=kind, codename=f"view_{kind.model}", defaults={"name": "舊金幣權限"},
        )[0] for kind in removed_types]
        group = old.get_model("auth", "Group").objects.create(name="仍保留的帳務群組")
        group.permissions.add(*permissions)
        author.user_permissions.add(*permissions)
        log = old.get_model("admin", "LogEntry").objects.create(
            user_id=author.pk, content_type=removed_types[3], object_id=str(product.pk),
            object_repr="舊兌換商品的歷史稽核", action_flag=2, change_message="上架",
        )
        activity = old.get_model("audit", "ActivityLog").objects.create(
            actor_id=reader.pk, category="billing", action="shop.order_placed", description="送出兌換訂單",
            target_type="exchange_order", target_id=exchange.order_no,
        )
        self.assertTrue((COIN_TABLES | READ_STAT_TABLES) <= set(connection.introspection.table_names()))

        current = self.upgrade()
        self.assertFalse((COIN_TABLES | READ_STAT_TABLES) & set(connection.introspection.table_names()))
        User = current.get_model("accounts", "User")
        self.assertNotIn("coins", {field.name for field in User._meta.fields})
        self.assertEqual(User.objects.get(pk=reader.pk).credits, 2700)
        self.assertEqual(User.objects.get(pk=author.pk).credits, 10)
        self.assertEqual(current.get_model("accounts", "CreditTransaction").objects.filter(user_id=reader.pk).count(), 2)
        stored_packs = current.get_model("accounts", "SupportPack").objects
        self.assertEqual(
            [stored_packs.get(pk=pack.pk).price_twd for pack in (coin_pack, cash_pack, free_pack)],
            [math.ceil(351 / 2), 150, 0],
        )
        stored_purchases = current.get_model("accounts", "SupportPackPurchase").objects
        self.assertEqual(stored_purchases.get(pk=coin_purchase.pk).credits_granted, 1500)
        self.assertEqual(stored_purchases.get(pk=cash_purchase.pk).price_twd_snapshot, 300)
        stored_orders = current.get_model("payments", "PaymentOrder").objects
        self.assertEqual(
            [(row.kind, row.status, row.amount_twd, row.ecpay_trade_no) for row in stored_orders.order_by("merchant_trade_no")],
            [("coin_topup", "pending", 100, ""), ("support_pack", "paid", 300, ""), ("coin_topup", "paid", 250, "2611231619400001")],
        )
        self.assertEqual(stored_orders.get(pk=cash_order.pk).purchase_id, cash_purchase.pk)
        self.assertEqual(stored_orders.filter(pk__in=[paid_topup.pk, open_topup.pk]).count(), 2)
        self.assertEqual(current.get_model("books", "Book").objects.get(pk=book.pk).title, book.title)
        self.assertEqual(current.get_model("books", "Chapter").objects.get(pk=chapter.pk).content, "保留正文")
        self.assertNotIn("coins_per_twd", {field.name for field in current.get_model("core", "SiteConfiguration")._meta.fields})

        stored_texts = current.get_model("core", "SiteText").objects
        self.assertFalse(stored_texts.filter(key__in=removed).exists())
        for key, (_, new_text) in replacements.items():
            with self.subTest(key=key):
                self.assertEqual(stored_texts.get(key=key).text, customized.get(key, new_text))
        self.assertEqual(stored_texts.get(key="footer.col_wallet").description, "頁尾：credit 儲值欄標題")
        self.assertEqual(stored_texts.get(key="home.title").text, customized["home.title"])
        for key in import_module("core.migrations.0082_remove_coins_and_insights").NEW_TEXTS:
            with self.subTest(new_key=key):
                self.assertTrue(stored_texts.filter(key=key).exists())

        self.assertFalse(current.get_model("auth", "Permission").objects.filter(pk__in=[item.pk for item in permissions]).exists())
        self.assertEqual(current.get_model("auth", "Group").objects.get(pk=group.pk).permissions.count(), 0)
        self.assertEqual(current.get_model("contenttypes", "ContentType").objects.filter(
            pk__in=[kind.pk for kind in removed_types],
        ).count(), len(removed_types))
        stored_log = current.get_model("admin", "LogEntry").objects.get(pk=log.pk)
        self.assertEqual((stored_log.object_repr, stored_log.change_message), (log.object_repr, log.change_message))
        stored_activity = current.get_model("audit", "ActivityLog").objects.get(pk=activity.pk)
        self.assertEqual((stored_activity.action, stored_activity.target_id), (activity.action, exchange.order_no))


# 本機模型退役後只接 OpenRouter：舊的 local/ 字首不再改道，跟其他模型 ID 一樣原樣送給 OpenRouter。
OPENROUTER_ONLY_CONFIG = {
    "openrouter_api_key": "openrouter-secret", "openrouter_base_url": "https://openrouter.ai/api/v1",
    "site_name_latin": "Texere", "llm_max_tokens": 512,
}


class RetiredLocalModelTests(TestCase):
    def setUp(self):
        self.config = SimpleNamespace(**OPENROUTER_ONLY_CONFIG)
        self.messages = [{"role": "user", "content": "寫一句話"}]

    @staticmethod
    def completion(content="雲端回覆"):
        response = MagicMock(spec=requests.Response)
        response.status_code = 200
        response.json.return_value = {"choices": [{"message": {"content": content}, "finish_reason": "stop"}]}
        return response

    def stream(self, pieces):
        response = self.completion()
        response.iter_lines.return_value = iter(
            "data: " + json.dumps({"choices": [{"delta": {"content": piece}}]}, ensure_ascii=False)
            for piece in pieces
        )
        return response

    def assert_sent_to_openrouter(self, post, model_id):
        self.assertEqual(post.call_args.args[0], "https://openrouter.ai/api/v1/chat/completions")
        self.assertEqual(post.call_args.kwargs["json"]["model"], model_id)
        self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], "Bearer openrouter-secret")

    def test_every_model_id_including_old_local_ones_is_sent_to_openrouter_unchanged(self):
        for model_id in ("x-ai/grok-4.7", "local/qwen-test"):
            with self.subTest(model_id=model_id):
                with patch("books.llm.transport.requests.post", return_value=self.completion()) as post:
                    self.assertEqual(services.complete_chat(model_id, self.messages, self.config), "雲端回覆")
                self.assert_sent_to_openrouter(post, model_id)
                with patch("books.llm.transport.requests.post", return_value=self.stream(["你", "好"])) as post:
                    self.assertEqual(list(services.stream_chat(model_id, self.messages, self.config)), ["你", "好"])
                self.assert_sent_to_openrouter(post, model_id)

    def test_no_model_can_be_called_without_the_openrouter_key(self):
        self.config.openrouter_api_key = ""
        for model_id in ("x-ai/grok-4.7", "local/qwen-test"):
            with self.subTest(model_id=model_id), patch("books.llm.transport.requests.post") as post:
                with self.assertRaises(LlmError) as caught:
                    services.complete_chat(model_id, self.messages, self.config)
                post.assert_not_called()
                self.assertEqual(caught.exception.text_key, "errors.no_api_key")

    def test_local_model_setting_and_admin_instructions_are_gone(self):
        self.assertFalse(hasattr(settings, "LOCAL_LLM_URL"))
        root = get_user_model().objects.create_superuser(
            username="openrouter-only-root", password=None, birth_date="1990-01-01",
        )
        self.client.force_login(root)
        response = self.client.get(reverse("admin:books_llmmodel_add"))
        self.assertContains(response, "OpenRouter 模型 ID")
        for word in ("local/", "TEXERE_LOCAL_LLM_URL", "本機模型"):
            with self.subTest(word=word):
                self.assertNotContains(response, word)

    def test_migration_deletes_local_model_rows_and_unlinks_their_conversations(self):
        migration = import_module("books.migrations.0034_remove_local_models")
        local = LlmModel.objects.create(name="本機 Qwen", vendor="本機", openrouter_id="local/models/qwen")
        kept = LlmModel.objects.create(name="Grok 4.7", vendor="xAI", openrouter_id="x-ai/grok-4.7")
        owner = get_user_model().objects.create_user(username="local-model-owner", birth_date="1990-01-01")
        old_chat = Conversation.objects.create(owner=owner, title="用過本機模型的對話", model=local)
        cloud_chat = Conversation.objects.create(owner=owner, title="雲端對話", model=kept)
        migration.remove_local_models(apps, SimpleNamespace(connection=connection))
        migration.remove_local_models(apps, SimpleNamespace(connection=connection))
        self.assertFalse(LlmModel.objects.filter(openrouter_id__startswith="local/").exists())
        self.assertTrue(LlmModel.objects.filter(pk=kept.pk).exists())
        old_chat.refresh_from_db()
        cloud_chat.refresh_from_db()
        self.assertEqual((old_chat.title, old_chat.model_id), ("用過本機模型的對話", None))
        self.assertEqual(cloud_chat.model_id, kept.pk)
