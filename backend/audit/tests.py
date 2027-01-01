"""稽核：紀錄要留得住，機密要留不下。

兩條主線互為表裡：

* **活動紀錄**要涵蓋登入、瀏覽、寫入與後台操作，而且刪帳號之後歷史還在；
* **details 的遮罩**要在每一層巢狀都生效——密碼、Token、提示詞與小說內文
  一個字都不能寫進資料庫。

AI 呼叫記錄鏈則相反：它就是要留原文，所以測的是「原文有沒有完整落地」、
「金鑰有沒有混進去」，以及「記錄失敗時會不會反過來弄壞正在生成的那一章」。
"""
import json
from io import StringIO
from unittest.mock import MagicMock, patch

from django.contrib import admin
from django.contrib.admin.models import LogEntry
from django.core.cache import cache
from django.core.management import call_command
from django.db import DatabaseError, connection
from django.test import RequestFactory, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.models import CreditTransaction, InviteCode, SupportPackPurchase, User
from books import services
from books.models import AuthorFollow, Book, BookUpdateSeen, Chapter, Character, LlmModel
from core.models import SiteConfiguration
from core.testing import keep_database_connection

from .ai_log import start_call
from .models import ActivityLog, AiCallLog
from .services import log_event


class AuthenticationActivityTests(TestCase):
    """登入、登出與匿名瀏覽都要留下紀錄，而且不留下密碼。"""

    password = "Correct-Horse-2026!"

    def setUp(self):
        """準備一個知道密碼的會員，才測得到登入成功與失敗兩條路。"""
        cache.clear()
        self.user = User.objects.create_user(
            birth_date="1990-01-01", username="audit-user",
            email="audit-user@example.com",
            password=self.password,
        )

    def test_anonymous_page_view_is_logged_without_an_actor(self):
        """訪客的瀏覽也要記，只是沒有操作者。"""
        response = self.client.get(
            reverse("books:home"),
            {"search": "private-query-value"},
            REMOTE_ADDR="203.0.113.42",
        )

        self.assertEqual(response.status_code, 200)
        activity = ActivityLog.objects.get(action="page.home_viewed")
        self.assertIsNone(activity.actor)
        self.assertEqual(activity.actor_label, "")
        self.assertEqual(activity.route_name, "books:home")
        self.assertEqual(activity.path, "/")
        self.assertEqual(activity.ip_address, "203.0.113.0")
        self.assertEqual(activity.details["query_keys"], ["search"])
        self.assertNotIn("private-query-value", json.dumps(activity.details))

    def test_successful_login_is_logged_for_the_authenticated_actor(self):
        """登入成功要記在「登入後」的那個身分上，不是匿名。"""
        response = self.client.post(
            reverse("accounts:login"),
            {"username": self.user.username, "password": self.password},
        )

        self.assertRedirects(
            response,
            reverse("books:home"),
            fetch_redirect_response=False,
        )
        activity = ActivityLog.objects.get(action="auth.login_succeeded")
        self.assertTrue(activity.succeeded)
        self.assertEqual(activity.actor, self.user)
        self.assertEqual(activity.actor_label, self.user.username)
        self.assertEqual(activity.status_code, 302)
        serialized = json.dumps(activity.details, ensure_ascii=False)
        self.assertNotIn(self.password, serialized)
        self.assertNotIn(self.user.username, serialized)

    def test_failed_login_is_logged_without_credentials(self):
        """登入失敗照樣要記，但帳號只留雜湊、密碼一個字都不留。"""
        wrong_password = "Wrong-Password-Must-Never-Be-Stored!"
        response = self.client.post(
            reverse("accounts:login"),
            {"username": self.user.username, "password": wrong_password},
        )

        self.assertEqual(response.status_code, 200)
        activity = ActivityLog.objects.get(action="auth.login_failed")
        self.assertFalse(activity.succeeded)
        self.assertIsNone(activity.actor)
        self.assertEqual(activity.status_code, 200)
        self.assertIn("identifier_fingerprint", activity.details)
        serialized = json.dumps(activity.details, ensure_ascii=False)
        self.assertNotIn(wrong_password, serialized)
        self.assertNotIn(self.user.username, serialized)


class UnreadableRequestTests(TestCase):
    """讀不出來的參數、資料庫不收的字元，都不能讓整筆紀錄消失——那等於可以躲掉稽核。"""

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_actions_done_with_an_unreadable_query_string_are_recorded(self):
        """參數多到 Django 拒讀，或用別的編碼夾帶落單的 surrogate：作品照樣刪掉了，要查得到是誰刪的。"""
        author = User.objects.create_user("query-author", birth_date="1990-01-01")
        self.client.force_login(author)
        for query, content_type in (("a&" * 1001, "application/json"), ("%2B2AA-=1", "application/json; charset=utf-7")):
            with self.subTest(content_type=content_type), self.assertNoLogs("audit", level="ERROR"):
                book = Book.objects.create(owner=author, title="要刪的作品")
                response = self.client.delete(f"{reverse('api:book', args=[book.pk])}?{query}", "{}", content_type=content_type)
                self.assertFalse(Book.objects.filter(pk=book.pk).exists())
                row = ActivityLog.objects.get(request_id=response["X-Request-ID"])
                self.assertEqual((row.action, row.actor, row.target_id), ("book.deleted", author, str(book.pk)))

    def test_forms_the_server_refuses_to_read_still_leave_a_record(self):
        """欄位過多，或宣告了非 UTF-8 編碼的表單，讀取時會擲例外。"""
        self.client.force_login(User.objects.create_superuser("form-admin", birth_date="1990-01-01"))
        form = "application/x-www-form-urlencoded"
        names = ("accounts:login", "accounts:account", "books:buy_support_pack", "admin:accounts_invitecode_changelist")
        with self.assertLogs("django.security", level="ERROR"):   # 欄位過多時 Django 自己會記一筆
            for body, content_type in (("a=1&" * 1001, form), ("a=1", f"{form}; charset=latin-1")):
                for name in names:
                    with self.subTest(name=name, content_type=content_type):
                        response = self.client.post(reverse(name), body, content_type=content_type)
                        self.assertEqual(response.status_code, 400)
                        self.assertFalse(ActivityLog.objects.get(request_id=response["X-Request-ID"]).succeeded)

    def test_requests_carrying_a_nul_character_still_leave_a_record(self):
        login, notification = reverse("accounts:login"), reverse("payments:ecpay_notification")
        self.client.force_login(User.objects.create_superuser("nul-admin", birth_date="1990-01-01"))
        for action, url, data in (
            ("page.home_viewed", "/?%00=1", None),
            ("auth.login_failed", f"{login}?%00=1", {"username": "nobody", "password": "wrong"}),
            ("billing.ecpay_notification_rejected", f"{notification}?%00=1", {"MerchantTradeNo": "TX1"}),
            ("billing.ecpay_notification_rejected", notification, {"MerchantTradeNo": "TX\x001"}),
            ("admin.list_submitted", reverse("admin:accounts_invitecode_changelist"), {"action": "\x00"}),
        ):
            with self.subTest(action=action, url=url):
                if action == "auth.login_failed":
                    self.client.logout()
                response = self.client.get(url) if data is None else self.client.post(url, data)
                row = ActivityLog.objects.get(request_id=response["X-Request-ID"])
                self.assertEqual(row.action, action)
                self.assertNotIn("\x00", row.target_id)

    def test_numeric_detail_keys_are_kept(self):
        row = log_event(action="test.event", description="測試", category="system", details={0: "a\x00b", "c\x00": [1]})
        self.assertEqual(row.details, {"0": "ab", "c": [1]})

    def test_removing_characters_does_not_defeat_redaction(self):
        details = {"pass\x00word": "絕不能存", "pass\ud800word": "絕不能存"}
        row = log_event(action="test.event", description="測試", category="system", details=details)
        self.assertEqual(row.details, {"password": "[REDACTED]"})


class SensitiveDetailsTests(TestCase):
    """遮罩：整份稽核設計的底線。"""

    def test_log_event_redacts_sensitive_values_at_every_nesting_level(self):
        """密碼、Token、內文在任何一層巢狀裡都要被遮掉，不是只擋最外層。"""
        secrets = {
            "password": "password-value-never-store",
            "api-token": "token-value-never-store",
            "email_address": "reader@example.com",
            "nested": {
                "chapter_content": "novel-content-never-store",
                "generation_prompt": "prompt-value-never-store",
                "safe_count": 12,
            },
        }

        activity = log_event(
            action="system.sanitizer_test",
            description="測試安全明細",
            category=ActivityLog.Category.SYSTEM,
            details=secrets,
        )

        self.assertIsNotNone(activity)
        self.assertEqual(activity.details["password"], "[REDACTED]")
        self.assertEqual(activity.details["api-token"], "[REDACTED]")
        self.assertEqual(activity.details["email_address"], "[REDACTED]")
        self.assertEqual(activity.details["nested"]["chapter_content"], "[REDACTED]")
        self.assertEqual(activity.details["nested"]["generation_prompt"], "[REDACTED]")
        self.assertEqual(activity.details["nested"]["safe_count"], 12)
        serialized = json.dumps(activity.details, ensure_ascii=False)
        for secret in (
            "password-value-never-store",
            "token-value-never-store",
            "reader@example.com",
            "novel-content-never-store",
            "prompt-value-never-store",
        ):
            self.assertNotIn(secret, serialized)


class BookActivityTests(TestCase):
    """寫入類操作：記「改了哪些欄位」，不記「改成什麼內容」。"""

    def setUp(self):
        """一個作者、一本書，用來發 PATCH。"""
        cache.clear()
        self.user = User.objects.create_user(
            birth_date="1990-01-01", username="author",
            email="author@example.com",
            password="Author-Password-2026!",
        )
        self.book = Book.objects.create(owner=self.user, title="原書名")
        self.client.force_login(self.user)

    def test_patch_logs_changed_field_names_but_not_field_contents(self):
        """欄位名進得了紀錄，書名與全局提示的內容進不去。"""
        private_values = {
            "title": "不可出現在稽核明細的新書名",
            "global_prompt": "不可保存的全局提示詞",
            "blurb": "不可保存的私人作品簡介",
            "content": "未知欄位中的小說內文也不可保存",
            "password": "未知欄位中的密碼也不可保存",
        }

        response = self.client.patch(
            reverse("api:book", args=[self.book.pk]),
            data=json.dumps(private_values),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        activity = ActivityLog.objects.get(action="book.updated")
        self.assertEqual(
            activity.details["changed_fields"],
            ["title", "global_prompt", "blurb"],
        )
        self.assertEqual(
            activity.details["route_parameters"],
            {"book_id": self.book.pk},
        )
        serialized = json.dumps(activity.details, ensure_ascii=False)
        for value in private_values.values():
            self.assertNotIn(value, serialized)


class ActivityLogRetentionTests(TestCase):
    """帳號刪了，歷史還要看得出當時是誰做的。"""

    def test_deleting_actor_sets_fk_null_and_keeps_actor_snapshot(self):
        """外鍵設為 NULL，但當時保存的帳號名稱快照留著。"""
        user = User.objects.create_user(birth_date="1990-01-01", username="departed-user")
        activity = log_event(
            actor=user,
            action="account.retention_test",
            description="測試會員刪除後保留紀錄",
            category=ActivityLog.Category.ACCOUNT,
        )
        activity_pk = activity.pk

        user.delete()

        retained = ActivityLog.objects.get(pk=activity_pk)
        self.assertIsNone(retained.actor)
        self.assertEqual(retained.actor_label, "departed-user")


class ReadOnlyAdminTests(TestCase):
    """稽核與帳務的後台一律唯讀——能改的紀錄不叫紀錄。"""

    def setUp(self):
        """做一個帶 superuser 的假 request，直接問各個 ModelAdmin 的權限。"""
        self.superuser = User.objects.create_superuser(
            birth_date="1990-01-01", username="admin-auditor",
            email="admin@example.com",
            password="Admin-Password-2026!",
        )
        self.request = RequestFactory().get("/admin/")
        self.request.user = self.superuser

    def test_audit_and_accounting_admins_allow_view_but_forbid_mutation(self):
        """看得到，但新增、修改、刪除全部要擋——連 superuser 也一樣。"""
        for model in (
            ActivityLog, LogEntry, AiCallLog, CreditTransaction, SupportPackPurchase, AuthorFollow, BookUpdateSeen,
        ):
            with self.subTest(model=model._meta.label):
                model_admin = admin.site._registry[model]
                self.assertTrue(model_admin.has_view_permission(self.request))
                self.assertFalse(model_admin.has_add_permission(self.request))
                self.assertFalse(model_admin.has_change_permission(self.request))
                self.assertFalse(model_admin.has_delete_permission(self.request))
                self.assertIsNone(model_admin.actions)

        for model in (User, Book, Chapter, Character):
            with self.subTest(delete_protected=model._meta.label):
                self.assertFalse(
                    admin.site._registry[model].has_delete_permission(self.request)
                )


class GenerationActivityLifecycleTests(TestCase):
    """章節生成的紀錄要涵蓋整段生命週期：開始、串流、完成。"""

    def setUp(self):
        """一個有餘額的作者與一本可生成的書。"""
        cache.clear()
        self.user = User.objects.create_user(
            birth_date="1990-01-01", username="stream-author",
            email="stream-author@example.com",
            password="Stream-Password-2026!",
            credits=100,
        )
        self.model = LlmModel.objects.create(
            name="測試模型",
            vendor="Test",
            openrouter_id="test/model",
            rate_per_kchars=10,
            is_active=True,
        )
        self.book = Book.objects.create(
            owner=self.user,
            title="串流測試作品",
            default_model=self.model,
            global_prompt="不應出現在活動紀錄的作品設定",
        )
        self.chapter = Chapter.objects.create(
            book=self.book,
            order=1,
            title="第一章",
            prompt="不應出現在活動紀錄的章節提示",
        )
        SiteConfiguration.objects.create(
            openrouter_api_key="test-openrouter-key",
            default_chapter_chars=100,
        )
        self.client.force_login(self.user)

    def test_consuming_sse_records_started_and_completed_lifecycle(self):
        """把 SSE 讀完，開始與完成兩筆紀錄都要在。"""
        extra_prompt = "不應出現在活動紀錄的一次性生成要求"
        url = reverse(
            "api:generations",
            args=[self.book.pk, self.chapter.pk],
        )

        with patch(
            "books.services.stream_chat",
            return_value=iter(["測試", "生成內容"]),
        ):
            response = self.client.post(
                url,
                data=json.dumps({"extra_prompt": extra_prompt}),
                content_type="application/json",
            )
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.streaming)
            started = ActivityLog.objects.get(action="ai.chapter_generation_started")
            self.assertFalse(
                ActivityLog.objects.filter(
                    action="ai.chapter_generation_completed"
                ).exists()
            )

            body = b"".join(response.streaming_content).decode("utf-8")

        completed = ActivityLog.objects.get(action="ai.chapter_generation_completed")
        self.assertEqual(completed.request_id, started.request_id)
        self.assertTrue(started.succeeded)
        self.assertTrue(completed.succeeded)
        self.assertEqual(started.actor, self.user)
        self.assertEqual(completed.actor, self.user)
        self.assertEqual(started.target_id, str(self.chapter.pk))
        self.assertEqual(completed.target_id, str(self.chapter.pk))
        self.assertIn('"done": true', body)

        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.status, Chapter.Status.DONE)
        self.assertEqual(self.chapter.content, "測試生成內容")

        serialized = json.dumps(
            [started.details, completed.details],
            ensure_ascii=False,
        )
        for private_value in (
            extra_prompt,
            self.book.global_prompt,
            self.chapter.prompt,
            self.chapter.content,
            "test-openrouter-key",
        ):
            self.assertNotIn(private_value, serialized)


class AdminRenderingTests(TestCase):
    """後台每一頁都要打得開——自訂顯示欄位最容易在這裡出錯。"""

    def setUp(self):
        """建好各表都至少有一筆資料，清單與編輯頁才渲染得到真正的內容。"""
        cache.clear()
        self.superuser = User.objects.create_superuser(
            birth_date="1990-01-01", username="render-admin",
            email="render-admin@example.com",
            password="Render-Admin-2026!",
        )
        self.book = Book.objects.create(owner=self.superuser, title="後台畫面測試")
        self.chapter = Chapter.objects.create(book=self.book, order=1, title="第一章")
        self.client.force_login(self.superuser)

    def test_main_admin_lists_and_change_forms_render(self):
        """主要的清單頁與編輯頁一次全掃過，任何一頁 500 都算失敗。"""
        list_urls = (
            reverse("admin:index"),
            reverse("admin:audit_activitylog_changelist"),
            reverse("admin:admin_logentry_changelist"),
            reverse("admin:accounts_user_changelist"),
            reverse("admin:accounts_credittransaction_changelist"),
            reverse("admin:accounts_supportpack_changelist"),
            reverse("admin:accounts_supportpackpurchase_changelist"),
            reverse("admin:accounts_invitecode_changelist"),
            reverse("admin:accounts_inviteredemption_changelist"),
            reverse("admin:books_book_changelist"),
            reverse("admin:books_chapter_changelist"),
            reverse("admin:books_character_changelist"),
            reverse("admin:core_siteconfiguration_changelist"),
            reverse("admin:core_sitetext_changelist"),
        )
        for url in list_urls:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)

        activity = ActivityLog.objects.order_by("pk").first()
        change_urls = (
            reverse("admin:audit_activitylog_change", args=[activity.pk]),
            reverse("admin:accounts_user_change", args=[self.superuser.pk]),
            reverse("admin:books_book_change", args=[self.book.pk]),
            reverse("admin:books_chapter_change", args=[self.chapter.pk]),
        )
        for url in change_urls:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)

        activity_page = self.client.get(
            reverse("admin:audit_activitylog_change", args=[activity.pk])
        ).content.decode("utf-8")
        self.assertNotIn('name="_save"', activity_page)
        self.assertNotIn("deletelink", activity_page)


class AdminActivityTests(TestCase):
    """後台操作在活動紀錄裡要分得出「打開來看」與「真的送出」，批次動作也要認得出是哪一個。"""

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.client.force_login(User.objects.create_superuser("event-admin", birth_date="1990-01-01"))
        self.codes = [InviteCode.objects.create(note=f"第 {number} 組") for number in range(3)]
        self.list_url = reverse("admin:accounts_invitecode_changelist")

    def event(self, response):
        """這次請求留下的那一筆：(事件, 是否成功, 執行的批次動作)。"""
        row = ActivityLog.objects.get(request_id=response["X-Request-ID"])
        self.assertEqual(row.category, ActivityLog.Category.ADMIN)
        return row.action, row.succeeded, row.details.get("admin_action")

    def test_opening_a_page_is_told_apart_from_submitting_it(self):
        code = self.codes[0]
        pages = {name: reverse(f"admin:accounts_invitecode_{name}", args=[code.pk]) for name in ("change", "delete", "history")}
        for action, response in (
            ("admin.list_viewed", self.client.get(self.list_url)),
            ("admin.list_viewed", self.client.head(self.list_url)),
            ("admin.add_form_viewed", self.client.get(reverse("admin:accounts_invitecode_add"))),
            ("admin.change_form_viewed", self.client.get(pages["change"])),
            ("admin.delete_form_viewed", self.client.get(pages["delete"])),
            ("admin.history_viewed", self.client.get(pages["history"])),
            ("admin.delete", self.client.post(pages["delete"], {"post": "yes"})),
        ):
            with self.subTest(action=action):
                self.assertEqual(self.event(response), (action, True, None))

    def test_a_bulk_delete_from_the_list_is_not_recorded_as_viewing(self):
        """選好之後先出現確認頁（還沒刪，記為未完成），按下確定才真的刪除。"""
        chosen = {"action": "delete_selected", "_selected_action": [code.pk for code in self.codes]}
        for confirmation, done, left in (({}, False, 3), ({"post": "yes"}, True, 0)):
            response = self.client.post(self.list_url, {**chosen, **confirmation})
            self.assertEqual(self.event(response), ("admin.list_submitted", done, "delete_selected"))
            self.assertEqual(InviteCode.objects.count(), left)


class AiCallLogTests(TestCase):
    """AI 呼叫記錄鏈：送出的提示與收回的輸出都要留得住原文。"""

    def setUp(self):
        """開啟記錄鏈、備好金鑰與一本可生成的書。"""
        self.enterContext(keep_database_connection())
        cache.clear()
        self.config = SiteConfiguration.get()
        self.config.openrouter_api_key = "sk-test"
        self.config.ai_log_enabled = True
        self.config.save()
        cache.clear()
        self.user = User.objects.create_user(
            birth_date="1990-01-01", username="ai-log-user", email="ai-log@example.com", password="Pw-2026-Test!",
        )
        self.user.credits = 500
        self.user.save(update_fields=["credits"])
        self.model = LlmModel.objects.create(
            name="測試模型", vendor="test", openrouter_id="test/model-a", rate_per_kchars=10,
        )
        self.book = Book.objects.create(owner=self.user, title="記錄鏈之書", default_model=self.model)
        self.chapter = Chapter.objects.create(book=self.book, order=1, title="用餐")
        self.client.force_login(self.user)

    def generate(self, payload=None):
        """打一次章節生成，測試都從這個入口進去。"""
        return self.client.post(
            reverse("api:generations", args=[self.book.pk, self.chapter.pk]),
            data=json.dumps(payload or {}),
            content_type="application/json",
        )

    # ── 串流生成 ──────────────────────────────────────────────────────

    # 只驗單次模型呼叫；mock 回應很短，關掉未達字數續寫（另見 books.test_generation_continuation）。
    @patch("books.application.generation.writing.CONTINUATION_MAX_ROUNDS", 0)
    def test_streaming_generation_records_the_prompt_and_the_output(self):
        """串流生成：送出的提示與收回的內文都要一字不差地落地。"""
        def fake_stream(model_id, messages, config, record=None):
            """替身：模擬 OpenRouter 的串流回應，順便把該記的都記進 record。"""
            record.request_sent(
                endpoint="https://openrouter.ai/api/v1/chat/completions",
                payload={"model": model_id, "messages": messages, "max_tokens": 8192, "stream": True},
                streaming=True,
            )
            for piece in ("第一段。", "第二段。"):
                record.append_delta(piece)
                yield piece

        with patch("books.services.stream_chat", side_effect=fake_stream):
            response = self.generate()
            b"".join(response.streaming_content)

        log = AiCallLog.objects.get()
        self.assertEqual(log.purpose, AiCallLog.Purpose.CHAPTER_GENERATION)
        self.assertEqual(log.status, AiCallLog.Status.SUCCEEDED)
        self.assertEqual(log.actor, self.user)
        self.assertEqual(log.model_ref, "test/model-a")
        self.assertTrue(log.streaming)
        self.assertEqual(log.stream_chunks, 2)
        # 收回什麼：原文一字不差
        self.assertEqual(log.response_text, "第一段。第二段。")
        self.assertEqual(log.response_chars, 8)
        # 送出什麼：system 與 user 提示都在
        self.assertEqual(log.message_count, 2)
        self.assertIn("中文長篇小說代筆作家", log.system_prompt)
        self.assertIn("現在請撰寫第一章〈用餐〉", log.user_prompt)
        self.assertGreater(log.prompt_chars, 0)
        self.assertIsNotNone(log.duration_ms)
        # 預扣依預估 8,000 字＝80；實際只寫了 8 字，照實扣最低的 1
        self.assertEqual(log.estimated_credits, 80)
        self.assertEqual(log.charged_credits, 1)

    @patch("books.application.generation.writing.CONTINUATION_MAX_ROUNDS", 0)
    def test_characters_the_database_refuses_do_not_lose_the_record(self):
        """指示帶半個表情符號、模型吐出空字元：點數扣了，紀錄不能停在「處理中」又查不到內容。"""
        def fake_stream(model_id, messages, config, record=None):
            record.request_sent(payload={"messages": [{"role": "user", "content": "半個表情\ud83d"}]})
            record.append_delta("第一段。\x00")
            yield "第一段。"

        with patch("books.services.stream_chat", side_effect=fake_stream):
            b"".join(self.generate().streaming_content)

        log = AiCallLog.objects.get()
        self.assertEqual((log.status, log.charged_credits), (AiCallLog.Status.SUCCEEDED, 1))
        self.assertEqual((log.user_prompt, log.response_text), ("半個表情", "第一段。"))

    def test_expand_mode_is_recorded_under_its_own_purpose(self):
        """延伸加長記在自己的用途底下，才拆得開它和一般生成的用量。"""
        Chapter.objects.filter(pk=self.chapter.pk).update(content="原稿。" * 100, word_count=300)

        def fake_stream(model_id, messages, config, record=None):
            """替身：模擬 OpenRouter 的串流回應，順便把該記的都記進 record。"""
            record.append_delta("擴寫後。")
            yield "擴寫後。"

        with patch("books.services.stream_chat", side_effect=fake_stream):
            b"".join(self.generate({"mode": "expand"}).streaming_content)

        self.assertEqual(AiCallLog.objects.get().purpose, AiCallLog.Purpose.CHAPTER_EXPANSION)

    def test_a_failed_stream_keeps_the_partial_output_and_the_error(self):
        """中途失敗：已經收到的片段與錯誤原因都要留著，那是追查的全部線索。"""
        def fake_stream(model_id, messages, config, record=None):
            """替身：模擬 OpenRouter 的串流回應，順便把該記的都記進 record。"""
            record.append_delta("寫到一半")
            yield "寫到一半"
            raise services.LlmError("模型回應中斷：供應商逾時")

        with patch("books.services.stream_chat", side_effect=fake_stream):
            b"".join(self.generate().streaming_content)

        log = AiCallLog.objects.get()
        self.assertEqual(log.status, AiCallLog.Status.FAILED)
        self.assertEqual(log.error_type, "LlmError")
        self.assertIn("供應商逾時", log.error_message)
        self.assertEqual(log.response_text, "寫到一半")   # 片段照留，方便追查

    def test_a_disconnect_is_recorded_with_what_the_reader_already_got(self):
        """使用者關掉視窗：記成「中途斷線」，並保留他已經看到的那一段。"""
        def fake_stream(model_id, messages, config, record=None):
            """替身：模擬 OpenRouter 的串流回應，順便把該記的都記進 record。"""
            record.append_delta("偷" * 2000)
            yield "偷" * 2000
            record.append_delta("後面還有")
            yield "後面還有"

        with patch("books.services.stream_chat", side_effect=fake_stream):
            response = self.generate()
            next(iter(response.streaming_content))
            response.close()

        log = AiCallLog.objects.get()
        self.assertEqual(log.status, AiCallLog.Status.DISCONNECTED)
        self.assertEqual(log.charged_credits, 20)
        self.assertEqual(log.response_chars, 2000)

    # ── 一次性呼叫 ────────────────────────────────────────────────────

    def test_prompt_fill_records_the_round_trip(self):
        """AI 補完（非串流）同樣要記下整趟來回。"""
        raw = json.dumps({"fields": [{"label": "世界觀", "value": "蒸汽時代"}], "supplement": "補充"})

        def fake(model_id, messages, config, **kwargs):
            """替身：模擬一次非串流的呼叫，順便把該記的都記進 record。"""
            record = kwargs["record"]
            record.request_sent(
                endpoint="https://openrouter.ai/api/v1/chat/completions",
                payload={"model": model_id, "messages": messages, "max_tokens": 4096},
            )
            record.response_received(text=raw, meta={"usage": {"total_tokens": 123}})
            return raw

        with patch("books.services.complete_chat", side_effect=fake):
            response = self.client.post(
                reverse("api:book_prompt_suggestions", args=[self.book.pk]),
                data=json.dumps({"labels": [], "values": [], "supplement": "", "instruction": "來一份"}),
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 201)
        log = AiCallLog.objects.get()
        self.assertEqual(log.purpose, AiCallLog.Purpose.BOOK_PROMPT_FILL)
        self.assertEqual(log.status, AiCallLog.Status.SUCCEEDED)
        self.assertFalse(log.streaming)
        self.assertEqual(log.response_text, raw)
        self.assertEqual(log.response_meta["usage"]["total_tokens"], 123)
        self.assertIn("來一份", log.user_prompt)
        self.assertEqual(log.target_type, "book")
        self.assertEqual(log.target_id, str(self.book.pk))

    def test_a_bad_payload_from_the_model_is_recorded_as_failed(self):
        """模型吐了不是 JSON 的東西：記成失敗，原文照留供比對。"""
        def fake(model_id, messages, config, **kwargs):
            """替身：模擬一次非串流的呼叫，順便把該記的都記進 record。"""
            kwargs["record"].response_received(text="這不是 JSON")
            return "這不是 JSON"

        with patch("books.services.complete_chat", side_effect=fake):
            response = self.client.post(
                reverse("api:book_prompt_suggestions", args=[self.book.pk]),
                data=json.dumps({"labels": [], "values": [], "supplement": "", "instruction": ""}),
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 502)
        log = AiCallLog.objects.get()
        self.assertEqual(log.status, AiCallLog.Status.FAILED)
        self.assertEqual(log.error_type, "LlmError")
        self.assertEqual(log.response_text, "這不是 JSON")   # 模型到底回了什麼，看得到

    # ── 串接、開關與保存上限 ──────────────────────────────────────────

    # 只驗單次模型呼叫；mock 回應很短，關掉未達字數續寫（另見 books.test_generation_continuation）。
    @patch("books.application.generation.writing.CONTINUATION_MAX_ROUNDS", 0)
    def test_the_chain_shares_the_request_id_with_the_activity_log(self):
        """同一次請求的活動紀錄與 AI 記錄共用 request_id，後台才跳轉得過去。"""
        def fake_stream(model_id, messages, config, record=None):
            """替身：模擬 OpenRouter 的串流回應，順便把該記的都記進 record。"""
            record.append_delta("內文。")
            yield "內文。"

        with patch("books.services.stream_chat", side_effect=fake_stream):
            b"".join(self.generate().streaming_content)

        log = AiCallLog.objects.get()
        chained = ActivityLog.objects.filter(request_id=log.request_id)
        self.assertTrue(chained.filter(action="ai.chapter_generation_started").exists())
        self.assertTrue(chained.filter(action="ai.chapter_generation_completed").exists())

    def test_turning_the_setting_off_records_nothing(self):
        """後台關掉記錄鏈就一筆都不留，但生成本身照常完成。"""
        self.config.ai_log_enabled = False
        self.config.save()
        cache.clear()

        def fake_stream(model_id, messages, config, record=None):
            """替身：模擬 OpenRouter 的串流回應，順便把該記的都記進 record。"""
            record.append_delta("內文。")
            yield "內文。"

        with patch("books.services.stream_chat", side_effect=fake_stream):
            response = self.generate()
            b"".join(response.streaming_content)

        self.assertEqual(response.status_code, 200)          # 生成照常
        self.assertFalse(AiCallLog.objects.exists())         # 但不留紀錄
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.status, Chapter.Status.DONE)

    def test_oversized_content_is_clipped_and_flagged(self):
        """超長內容截斷並標記，看紀錄的人才不會把「被切掉」當成「模型只吐這麼多」。"""
        self.config.ai_log_max_chars = 50
        self.config.save()
        cache.clear()

        def fake_stream(model_id, messages, config, record=None):
            """替身：模擬 OpenRouter 的串流回應，順便把該記的都記進 record。"""
            record.request_sent(payload={"model": model_id, "messages": messages})
            record.append_delta("長" * 500)
            yield "長" * 500

        with patch("books.services.stream_chat", side_effect=fake_stream):
            b"".join(self.generate().streaming_content)

        log = AiCallLog.objects.get()
        self.assertTrue(log.truncated)
        self.assertEqual(log.response_chars, 500)            # 真實長度照實記
        self.assertLess(len(log.response_text), 200)         # 但只留前段
        self.assertIn("已達保存上限", log.response_text)

    def test_a_logging_failure_never_breaks_the_generation(self):
        """資料庫寫不進去時，生成照樣完成——稽核不能反過來弄壞正事。"""
        def fake_stream(model_id, messages, config, record=None):
            """替身：模擬 OpenRouter 的串流回應，順便把該記的都記進 record。"""
            record.append_delta("內文。")
            yield "內文。"

        with patch("books.services.stream_chat", side_effect=fake_stream), \
                patch("audit.ai_log.AiCallLog.save", side_effect=DatabaseError("boom")), \
                self.assertLogs("audit.ai_log", level="ERROR"):
            response = self.generate()
            b"".join(response.streaming_content)

        self.assertEqual(response.status_code, 200)
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.status, Chapter.Status.DONE)

    def test_closing_a_call_does_not_write_the_prompt_again(self):
        """送出時已經存過數萬字的提示；結案只補上收回的部分，不再整份重寫一次。"""
        prompt = [{"role": "user", "content": "請撰寫第一章。" * 50}]
        record = start_call(purpose=AiCallLog.Purpose.OTHER, actor=self.user)
        record.request_sent(endpoint="https://openrouter.ai/x", payload={"messages": prompt}, streaming=True)
        record.append_delta("收回的內文。")

        with CaptureQueriesContext(connection) as queries:
            record.finish(charged_credits=3)

        written = [query["sql"] for query in queries if query["sql"].startswith("UPDATE")]
        self.assertEqual(len(written), 1)
        self.assertNotIn("request_messages", written[0])
        log = AiCallLog.objects.get()
        self.assertEqual(log.request_messages, prompt)
        self.assertEqual((log.response_text, log.charged_credits), ("收回的內文。", 3))
        self.assertIsNotNone(log.finished_at)

    def test_sending_again_replaces_the_stored_prompt(self):
        """供應商不接受參數時會改一版重送，紀錄要留最後真正送出的那一份。"""
        record = start_call(purpose=AiCallLog.Purpose.OTHER, actor=self.user)
        for content in ("第一次送出的提示", "重送的提示"):
            record.request_sent(payload={"messages": [{"role": "user", "content": content}]})
        record.finish(response_text="內文。")
        log = AiCallLog.objects.get()
        self.assertEqual(log.request_messages, [{"role": "user", "content": "重送的提示"}])
        self.assertEqual((log.prompt_chars, log.response_text), (5, "內文。"))

    def test_closing_a_call_stores_the_prompt_when_the_first_write_failed(self):
        """送出當下寫入失敗（資料庫忙碌），結案時仍要補回提示與傳輸細節。"""
        prompt = [{"role": "user", "content": "請撰寫第一章。"}]
        record = start_call(purpose=AiCallLog.Purpose.OTHER, actor=self.user)
        with patch("audit.ai_log.AiCallLog.save", side_effect=DatabaseError("busy")), \
                self.assertLogs("audit.ai_log", level="ERROR"):
            record.request_sent(endpoint="https://openrouter.ai/x", payload={"messages": prompt}, streaming=True)
        self.assertEqual(AiCallLog.objects.get().request_messages, [])

        record.finish(response_text="內文。")

        log = AiCallLog.objects.get()
        self.assertEqual(log.request_messages, prompt)
        self.assertEqual((log.endpoint, log.message_count, log.streaming), ("https://openrouter.ai/x", 1, True))
        self.assertEqual(log.response_text, "內文。")

    # 只驗單次模型呼叫；mock 回應很短，關掉未達字數續寫（另見 books.test_generation_continuation）。
    @patch("books.application.generation.writing.CONTINUATION_MAX_ROUNDS", 0)
    def test_the_api_key_never_reaches_the_record(self):
        """金鑰絕不能出現在記錄鏈的任何一個欄位裡。"""
        def fake_stream(model_id, messages, config, record=None):
            """替身：模擬 OpenRouter 的串流回應，順便把該記的都記進 record。"""
            record.request_sent(
                endpoint="https://openrouter.ai/api/v1/chat/completions",
                payload={
                    "model": model_id, "messages": messages,
                    "max_tokens": 8192, "api_key": "sk-test-should-not-persist",
                },
            )
            record.append_delta("內文。")
            yield "內文。"

        with patch("books.services.stream_chat", side_effect=fake_stream):
            b"".join(self.generate().streaming_content)

        log = AiCallLog.objects.get()
        self.assertNotIn("api_key", log.request_params)
        self.assertNotIn("sk-test", json.dumps(log.request_params))
        self.assertEqual(log.request_params["max_tokens"], 8192)

    # ── 後台 ──────────────────────────────────────────────────────────

    def test_only_superusers_can_open_the_record_chain(self):
        """記錄鏈含會員創作，一般 staff 連頁面都打不開。"""
        staff = User.objects.create_user(
            birth_date="1990-01-01", username="staff-only", email="staff@example.com", password="Pw-2026-Test!",
        )
        staff.is_staff = True
        staff.save(update_fields=["is_staff"])
        model_admin = admin.site._registry[AiCallLog]
        request = RequestFactory().get("/admin/")

        request.user = staff
        self.assertFalse(model_admin.has_view_permission(request))
        self.assertFalse(model_admin.has_module_permission(request))

        request.user = User.objects.create_superuser(
            birth_date="1990-01-01", username="root-user", email="root@example.com", password="Pw-2026-Test!",
        )
        self.assertTrue(model_admin.has_view_permission(request))
        # 任何人都不能改、不能刪、不能新增
        self.assertFalse(model_admin.has_add_permission(request))
        self.assertFalse(model_admin.has_change_permission(request))
        self.assertFalse(model_admin.has_delete_permission(request))

    def test_purge_command_removes_only_expired_records(self):
        """清除指令只動過期的那些，還在保留期內的一筆都不碰。"""
        fresh = AiCallLog.objects.create(purpose=AiCallLog.Purpose.OTHER)
        stale = AiCallLog.objects.create(purpose=AiCallLog.Purpose.OTHER)
        AiCallLog.objects.filter(pk=stale.pk).update(
            created_at=timezone.now() - timezone.timedelta(days=120)
        )

        call_command("purge_ai_logs", days=90, verbosity=0)

        self.assertEqual(list(AiCallLog.objects.values_list("pk", flat=True)), [fresh.pk])

    def test_purge_command_keeps_everything_when_retention_is_zero(self):
        """保留天數 0 是「永久保留」，不是「全部刪光」。"""
        stale = AiCallLog.objects.create(purpose=AiCallLog.Purpose.OTHER)
        AiCallLog.objects.filter(pk=stale.pk).update(
            created_at=timezone.now() - timezone.timedelta(days=999)
        )

        call_command("purge_ai_logs", days=0, verbosity=0)

        self.assertTrue(AiCallLog.objects.filter(pk=stale.pk).exists())

    def _expired_record(self):
        record = AiCallLog.objects.create(purpose=AiCallLog.Purpose.OTHER)
        AiCallLog.objects.filter(pk=record.pk).update(
            created_at=timezone.now() - timezone.timedelta(days=120)
        )
        return record

    def test_purge_command_dry_run_reports_the_count_and_deletes_nothing(self):
        """試跑報的是真的會被清掉的筆數，而且一筆都不刪。"""
        AiCallLog.objects.create(purpose=AiCallLog.Purpose.OTHER)
        self._expired_record()
        self._expired_record()
        output = StringIO()

        call_command("purge_ai_logs", days=90, dry_run=True, stdout=output)

        self.assertIn("共 2 筆", output.getvalue())
        self.assertEqual(AiCallLog.objects.count(), 3)

    def test_purge_command_does_not_count_the_table_before_deleting(self):
        """實際清除時不先數一遍：筆數只有試跑用得到，而這是全站長得最快的一張表。"""
        stale = self._expired_record()

        with CaptureQueriesContext(connection) as queries:
            call_command("purge_ai_logs", days=90, verbosity=0)

        self.assertFalse(AiCallLog.objects.filter(pk=stale.pk).exists())
        self.assertEqual([query["sql"] for query in queries if "COUNT(" in query["sql"].upper()], [])


class AiCallLogTransportTests(TestCase):
    """不 mock 服務層，改攔 requests：驗證 books.services 真的有把原文餵進記錄鏈。"""

    def setUp(self):
        """不 mock 服務層時要有完整的一本書與可用的金鑰，requests 才走得到攔截點。"""
        cache.clear()
        config = SiteConfiguration.get()
        config.openrouter_api_key = "sk-secret-key-value"
        config.ai_log_enabled = True
        config.save()
        cache.clear()
        self.user = User.objects.create_user(
            birth_date="1990-01-01", username="transport-user", email="transport@example.com", password="Pw-2026-Test!",
        )
        self.user.credits = 500
        self.user.save(update_fields=["credits"])
        self.model = LlmModel.objects.create(
            name="測試模型", vendor="test", openrouter_id="test/model-a", rate_per_kchars=10,
        )
        self.book = Book.objects.create(owner=self.user, title="傳輸之書", default_model=self.model)
        self.chapter = Chapter.objects.create(book=self.book, order=1, title="用餐")
        self.client.force_login(self.user)

    @staticmethod
    def _sse_response(chunks, usage=None):
        """假一個 OpenRouter 串流回應。"""
        lines = [
            "data: " + json.dumps(
                {"id": "gen-abc", "model": "test/model-a", "choices": [{"delta": {"content": c}}]}
            )
            for c in chunks
        ]
        lines.append("data: " + json.dumps({
            "choices": [{"delta": {}, "finish_reason": "stop"}],
            "usage": usage or {"prompt_tokens": 11, "completion_tokens": 22, "total_tokens": 33},
        }))
        lines.append("data: [DONE]")
        resp = MagicMock()
        resp.status_code = 200
        resp.iter_lines.return_value = iter(lines)
        resp.__enter__.return_value = resp
        resp.__exit__.return_value = False
        return resp

    # 只驗單次模型呼叫；mock 回應很短，關掉未達字數續寫（另見 books.test_generation_continuation）。
    @patch("books.application.generation.writing.CONTINUATION_MAX_ROUNDS", 0)
    def test_the_service_layer_records_the_streamed_round_trip(self):
        """不 mock 服務層、改攔 requests：確認原文真的是從服務層餵進記錄鏈的。"""
        with patch(
            "books.llm.transport.requests.post",
            return_value=self._sse_response(["第一段。", "第二段。"]),
        ) as posted:
            response = self.client.post(
                reverse("api:generations", args=[self.book.pk, self.chapter.pk]),
                data=json.dumps({}), content_type="application/json",
            )
            b"".join(response.streaming_content)

        log = AiCallLog.objects.get()
        self.assertEqual(log.status, AiCallLog.Status.SUCCEEDED)
        self.assertEqual(log.endpoint, "https://openrouter.ai/api/v1/chat/completions")
        self.assertEqual(log.http_status, 200)
        self.assertEqual(log.response_text, "第一段。第二段。")
        self.assertEqual(log.stream_chunks, 2)
        # 送出的 payload 原封不動記下來
        self.assertEqual(log.request_params["model"], "test/model-a")
        self.assertIs(log.request_params["stream"], True)
        self.assertEqual(log.request_params["max_tokens"], 16384)
        self.assertEqual([m["role"] for m in log.request_messages], ["system", "user"])
        # 送出去的提示與 requests 真正收到的完全一致
        sent = posted.call_args.kwargs["json"]["messages"]
        self.assertEqual(log.request_messages, sent)
        # 供應商中繼資料：token 用量與 finish_reason
        self.assertEqual(log.response_meta["usage"]["total_tokens"], 33)
        self.assertEqual(log.response_meta["finish_reason"], "stop")
        self.assertEqual(log.response_meta["id"], "gen-abc")
        # header 裡的金鑰有送出去，但一個字都沒進資料庫
        self.assertIn("sk-secret-key-value", posted.call_args.kwargs["headers"]["Authorization"])
        self.assertNotIn("sk-secret-key-value", json.dumps(log.request_params))
        self.assertNotIn("sk-secret-key-value", log.endpoint)

    def test_an_upstream_error_status_is_recorded(self):
        """供應商回錯誤狀態時，HTTP 狀態碼與錯誤訊息都要進得了紀錄。"""
        resp = MagicMock()
        resp.status_code = 429
        resp.__enter__.return_value = resp
        resp.__exit__.return_value = False

        with patch("books.llm.transport.requests.post", return_value=resp):
            response = self.client.post(
                reverse("api:generations", args=[self.book.pk, self.chapter.pk]),
                data=json.dumps({}), content_type="application/json",
            )
            b"".join(response.streaming_content)

        log = AiCallLog.objects.get()
        self.assertEqual(log.status, AiCallLog.Status.FAILED)
        self.assertEqual(log.http_status, 429)
        self.assertEqual(log.error_type, "LlmError")
        self.assertIn("流量限制", log.error_message)
        # 沒收到內容，但送出去的提示留著——這正是要追查的東西
        self.assertEqual(log.response_text, "")
        self.assertEqual(log.message_count, 2)

    def test_the_service_layer_records_a_non_streaming_round_trip(self):
        """非串流的呼叫走另一條路，同樣要完整記錄。"""
        payload = json.dumps({"fields": [{"label": "世界觀", "value": "蒸汽時代"}], "supplement": ""})
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {
            "id": "gen-xyz",
            "choices": [{"message": {"content": payload}, "finish_reason": "stop"}],
            "usage": {"total_tokens": 88},
        }

        with patch("books.llm.transport.requests.post", return_value=resp):
            response = self.client.post(
                reverse("api:book_prompt_suggestions", args=[self.book.pk]),
                data=json.dumps(
                    {"labels": [], "values": [], "supplement": "", "instruction": "來一份"}
                ),
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 201)
        log = AiCallLog.objects.get()
        self.assertEqual(log.status, AiCallLog.Status.SUCCEEDED)
        self.assertFalse(log.streaming)
        self.assertNotIn("stream", log.request_params)
        self.assertEqual(log.response_text, payload)
        self.assertEqual(log.response_meta["usage"]["total_tokens"], 88)
        self.assertEqual(log.response_meta["finish_reason"], "stop")
        self.assertEqual(log.stream_chunks, 0)

    def test_a_null_content_reply_still_keeps_what_the_model_returned(self):
        """模型回了 null——使用者看到失敗，後台仍要知道供應商到底回什麼。"""
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {
            "choices": [{"message": {"content": None}, "finish_reason": "length"}],
            "usage": {"total_tokens": 4096},
        }

        with patch("books.llm.transport.requests.post", return_value=resp):
            response = self.client.post(
                reverse("api:book_prompt_suggestions", args=[self.book.pk]),
                data=json.dumps(
                    {"labels": [], "values": [], "supplement": "", "instruction": "來一份"}
                ),
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 502)
        log = AiCallLog.objects.get()
        self.assertEqual(log.status, AiCallLog.Status.FAILED)
        self.assertEqual(log.response_meta["finish_reason"], "length")
        self.assertEqual(log.response_meta["usage"]["total_tokens"], 4096)
        self.assertIn("沒有回傳可用內容", log.error_message)


class AiCallLogAdminRenderTests(TestCase):
    """後台兩個頁面真的打得開，且會員內容不會外流給非 superuser。"""

    def setUp(self):
        """先造好一筆記錄鏈與對應的活動紀錄，兩個後台頁面才有東西可渲染。"""
        cache.clear()
        self.root = User.objects.create_superuser(
            birth_date="1990-01-01", username="root-render", email="root-render@example.com", password="Pw-2026-Test!",
        )
        self.log = AiCallLog.objects.create(
            purpose=AiCallLog.Purpose.CHAPTER_GENERATION,
            status=AiCallLog.Status.SUCCEEDED,
            actor=self.root,
            actor_label=self.root.username,
            target_type="chapter",
            target_id="7",
            target_repr="章節 #7 第一章〈用餐〉",
            model_ref="test/model-a",
            model_name="測試模型",
            streaming=True,
            request_messages=[
                {"role": "system", "content": "你是代筆作家。"},
                {"role": "user", "content": "請撰寫第一章。"},
            ],
            request_params={"model": "test/model-a", "max_tokens": 8192, "stream": True},
            prompt_chars=14,
            message_count=2,
            response_text="生成出來的內文。",
            response_chars=8,
            response_meta={"usage": {"total_tokens": 33}},
            duration_ms=1234,
            estimated_credits=20,
            charged_credits=1,
        )

    def test_superuser_sees_the_prompt_and_the_output_on_the_detail_page(self):
        """superuser 打開詳情頁，提示與模型輸出都要看得到。"""
        self.client.force_login(self.root)

        listing = self.client.get(reverse("admin:audit_aicalllog_changelist"))
        self.assertEqual(listing.status_code, 200)
        self.assertContains(listing, "測試模型")

        detail = self.client.get(reverse("admin:audit_aicalllog_change", args=[self.log.pk]))
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, "你是代筆作家。")
        self.assertContains(detail, "請撰寫第一章。")
        self.assertContains(detail, "生成出來的內文。")
        self.assertContains(detail, "1,234 ms")

    def test_a_plain_staff_member_is_turned_away(self):
        """一般 staff 被擋在門外，連選單都不該出現。"""
        staff = User.objects.create_user(
            birth_date="1990-01-01", username="staff-render", email="staff-render@example.com", password="Pw-2026-Test!",
        )
        staff.is_staff = True
        staff.is_superuser = False
        staff.save(update_fields=["is_staff", "is_superuser"])
        self.client.force_login(staff)

        listing = self.client.get(reverse("admin:audit_aicalllog_changelist"))
        self.assertEqual(listing.status_code, 403)
        detail = self.client.get(reverse("admin:audit_aicalllog_change", args=[self.log.pk]))
        self.assertEqual(detail.status_code, 403)
        # 首頁選單也不該出現這張表
        index = self.client.get(reverse("admin:index"))
        self.assertNotContains(index, "AI 呼叫記錄鏈")

    def test_the_activity_log_detail_links_across_to_the_chain(self):
        """活動紀錄的詳情頁要給得出跳往記錄鏈的連結。"""
        activity = log_event(
            action="ai.chapter_generation_completed",
            description="章節生成完成",
            category=ActivityLog.Category.AI,
            actor=self.root,
            request_id=self.log.request_id,
        )
        self.client.force_login(self.root)

        detail = self.client.get(reverse("admin:audit_activitylog_change", args=[activity.pk]))
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, "查看這次請求的 1 筆 AI 呼叫記錄")
        self.assertContains(detail, f"?q={self.log.request_id}")

    def test_following_the_request_id_link_uses_the_index_instead_of_scanning_every_column(self):
        """兩張表互相跳轉帶的是完整 request_id；對十個欄位做模糊搜尋會讀過整張表。"""
        activity = log_event(
            action="ai.chapter_generation_completed", description="章節生成完成",
            category=ActivityLog.Category.AI, actor=self.root, request_id=self.log.request_id,
        )
        other = AiCallLog.objects.create(purpose=AiCallLog.Purpose.OTHER, model_name="別次請求")
        self.client.force_login(self.root)
        for name, expected in (("audit_aicalllog", self.log.pk), ("audit_activitylog", activity.pk)):
            with self.subTest(name), CaptureQueriesContext(connection) as queries:
                response = self.client.get(reverse(f"admin:{name}_changelist"), {"q": str(self.log.request_id)})
                self.assertEqual([row.pk for row in response.context["cl"].result_list], [expected])
                self.assertFalse([query["sql"] for query in queries if " LIKE " in query["sql"]])

        # 其他關鍵字維持原本的逐欄搜尋。
        response = self.client.get(reverse("admin:audit_aicalllog_changelist"), {"q": "別次請求"})
        self.assertEqual([row.pk for row in response.context["cl"].result_list], [other.pk])

    def test_searching_an_unknown_request_id_finds_nothing(self):
        """查無此 request_id 時退回原本的搜尋，結果同樣是空的。"""
        self.client.force_login(self.root)
        response = self.client.get(
            reverse("admin:audit_aicalllog_changelist"), {"q": "00000000-0000-4000-8000-000000000000"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context["cl"].result_list), [])

    def test_the_list_does_not_load_the_full_prompts_and_outputs(self):
        """清單只顯示字數；把每列數萬字的原文載回來只是白白佔記憶體。詳情頁仍一次讀齊。"""
        self.client.force_login(self.root)
        with CaptureQueriesContext(connection) as queries:
            self.client.get(reverse("admin:audit_aicalllog_changelist"))
        for column in ("request_messages", "response_text"):
            self.assertFalse([query["sql"] for query in queries if column in query["sql"]], column)

    def test_model_link_is_only_given_while_the_admin_model_still_exists(self):
        """模型在後台被刪掉後，名稱快照照留，但不再連到已不存在的編輯頁。"""
        model = LlmModel.objects.create(name="測試模型", vendor="Test", openrouter_id="test/model-a")
        AiCallLog.objects.filter(pk=self.log.pk).update(model_pk=model.pk)
        edit_url = reverse("admin:books_llmmodel_change", args=[model.pk])
        self.client.force_login(self.root)
        pages = (
            reverse("admin:audit_aicalllog_changelist"),
            reverse("admin:audit_aicalllog_change", args=[self.log.pk]),
        )

        for url in pages:
            self.assertContains(self.client.get(url), edit_url)

        model.delete()

        for url in pages:
            response = self.client.get(url)
            self.assertNotContains(response, edit_url)
            self.assertContains(response, "測試模型")

    def test_model_link_check_costs_the_same_queries_for_any_number_of_rows(self):
        """清單判斷模型還在不在，查詢量不隨筆數增加（一半的記錄指向已刪除的模型）。"""
        alive = LlmModel.objects.create(name="仍在的模型", vendor="Test", openrouter_id="test/alive")
        gone = LlmModel.objects.create(name="已刪的模型", vendor="Test", openrouter_id="test/gone")
        gone_pk = gone.pk
        gone.delete()
        self.client.force_login(self.root)
        url = reverse("admin:audit_aicalllog_changelist")

        def query_count():
            with CaptureQueriesContext(connection) as queries:
                self.assertEqual(self.client.get(url).status_code, 200)
            return len(queries)

        AiCallLog.objects.filter(pk=self.log.pk).update(model_pk=alive.pk)
        few = query_count()
        for i in range(8):
            AiCallLog.objects.create(
                purpose=AiCallLog.Purpose.OTHER, model_name="快照", model_ref="test/x",
                model_pk=alive.pk if i % 2 else gone_pk,
            )
        self.assertEqual(AiCallLog.objects.count(), 9)
        self.assertEqual(query_count(), few)


class PromptFillFormatTests(TestCase):
    """要求供應商輸出合法 JSON，以及供應商不吃這個參數時的退路。"""

    def setUp(self):
        """準備一本書與一顆模型，用來反覆打「AI 補全局提示」。"""
        cache.clear()
        config = SiteConfiguration.get()
        config.openrouter_api_key = "sk-test"
        config.ai_log_enabled = True
        config.save()
        cache.clear()
        self.user = User.objects.create_user(
            birth_date="1990-01-01", username="format-user", email="format@example.com", password="Pw-2026-Test!",
        )
        self.user.credits = 500
        self.user.save(update_fields=["credits"])
        self.model = LlmModel.objects.create(
            name="測試模型", vendor="test", openrouter_id="test/model-a", rate_per_kchars=10,
        )
        self.book = Book.objects.create(owner=self.user, title="格式之書", default_model=self.model)
        self.client.force_login(self.user)

    GOOD = json.dumps({"fields": [{"label": "世界觀", "value": "霧海"}], "supplement": ""})
    # 真實故障的形狀：內容全對，收尾多一個 ]
    BROKEN = (
        '{"fields": [{"label": "世界觀", "value": "霧海"}, '
        '{"label": "文風", "value": "冷冽"}]], "supplement": ""}'
    )

    @staticmethod
    def _reply(content, status=200):
        """組一個假的 requests 回應物件；status>=400 時回錯誤形狀。"""
        resp = MagicMock()
        resp.status_code = status
        resp.json.return_value = (
            {"choices": [{"message": {"content": content}, "finish_reason": "stop"}]}
            if status < 400 else {"error": {"message": "response_format is not supported"}}
        )
        return resp

    def fill(self):
        """打一次「AI 補全局提示」，測試都從這個入口進去。"""
        return self.client.post(
            reverse("api:book_prompt_suggestions", args=[self.book.pk]),
            data=json.dumps({"labels": [], "values": [], "supplement": "", "instruction": "來一份"}),
            content_type="application/json",
        )

    def test_the_request_asks_the_provider_for_valid_json(self):
        """送出時要帶上 response_format，請供應商保證輸出合法 JSON。"""
        with patch("books.llm.transport.requests.post", return_value=self._reply(self.GOOD)) as posted:
            self.assertEqual(self.fill().status_code, 201)

        self.assertEqual(
            posted.call_args.kwargs["json"]["response_format"], {"type": "json_object"}
        )
        self.assertEqual(AiCallLog.objects.get().request_params["response_format"],
                         {"type": "json_object"})

    def test_a_provider_that_rejects_the_parameter_gets_a_retry_without_it(self):
        """供應商不吃這個參數時自動去掉重試一次，不要因此整個失敗。"""
        replies = [self._reply(None, status=400), self._reply(self.GOOD)]

        with patch("books.llm.transport.requests.post", side_effect=replies) as posted:
            self.assertEqual(self.fill().status_code, 201)

        self.assertEqual(posted.call_count, 2)
        self.assertIn("response_format", posted.call_args_list[0].kwargs["json"])
        self.assertNotIn("response_format", posted.call_args_list[1].kwargs["json"])
        log = AiCallLog.objects.get()
        self.assertEqual(log.status, AiCallLog.Status.SUCCEEDED)
        self.assertTrue(log.response_meta["response_format_retry"])
        # 記錄下來的參數要是「真正成功送出的那一份」
        self.assertNotIn("response_format", log.request_params)

    def test_a_real_error_still_surfaces_after_the_retry(self):
        """重試之後仍是真的錯誤，就要照實往上拋，不能被退路吃掉。"""
        replies = [self._reply(None, status=400), self._reply(None, status=400)]

        with patch("books.llm.transport.requests.post", side_effect=replies):
            response = self.fill()

        self.assertEqual(response.status_code, 502)
        self.assertEqual(AiCallLog.objects.get().status, AiCallLog.Status.FAILED)

    def test_a_broken_reply_is_repaired_and_the_repair_is_recorded(self):
        """壞掉的 JSON 修好之後可以用，而且「修過」這件事要記下來。"""
        before = self.user.credits

        with patch("books.llm.transport.requests.post", return_value=self._reply(self.BROKEN)):
            response = self.fill()

        self.assertEqual(response.status_code, 201)
        rows = response.json()["details"]
        self.assertEqual([r["label"] for r in rows], ["世界觀", "文風"])
        log = AiCallLog.objects.get()
        self.assertEqual(log.status, AiCallLog.Status.SUCCEEDED)
        self.assertEqual(log.response_meta["json_repair"], "repaired")
        self.assertEqual(log.response_text, self.BROKEN)   # 壞掉的原文照留，方便回頭看
        # 內容有交付，就該照實計費，不是退款了事
        self.user.refresh_from_db()
        self.assertLess(self.user.credits, before)

    def test_a_clean_reply_records_no_repair(self):
        """本來就乾淨的回應不該被標記成修補過。"""
        with patch("books.llm.transport.requests.post", return_value=self._reply(self.GOOD)):
            self.assertEqual(self.fill().status_code, 201)

        self.assertNotIn("json_repair", AiCallLog.objects.get().response_meta)
