"""創作體驗。任務中心不得重送工作、重複扣款或讀出其他會員的資料。"""
from datetime import date, timedelta
from unittest.mock import patch
from uuid import uuid4

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import CreditReservation, User
from accounts.reservations import refund, reserve_group, settle
from audit.models import AiCallLog

from .generation_tasks import LIMIT, _reservations, generation_speeds
from .idea_models import PromptIdeaBatch
from .models import Book, Chapter, Character, LlmModel
from .story_models import CharacterLink, WritingDay


class CreatorExperienceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username="daily", credits=1000, birth_date="1990-01-01")
        cls.outsider = User.objects.create_user(username="other")
        cls.model = LlmModel.objects.create(name="Quick", openrouter_id="test/quick")
        cls.book = Book.objects.create(owner=cls.owner, title="露水", default_model=cls.model)
        cls.chapter = Chapter.objects.create(book=cls.book, order=1, title="晨間", content="不能透露的章節內文")
        cls.story = reverse("books:story_tools", args=[cls.book.pk])
        cls.tasks = reverse("books:generation_tasks")

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.client.force_login(self.owner)

    def test_chapter_steps_share_a_task_and_can_be_filtered_without_settling_it(self):
        holds = reserve_group(
            self.owner, {"chapter": 20, "notes": 3, "recap": 2}, operation_id=uuid4(), target_id=self.chapter.pk,
        )
        settle(self.owner, holds["chapter"], 11, "測試")
        refund(self.owner, holds["notes"])
        for tab in ["", "pending", "returned"]:
            response = self.client.get(self.tasks, {"filter": tab})
            self.assertEqual(len(response.context["tasks"]), 1)
            row = response.context["tasks"][0]
            self.assertEqual((row["pending"], row["paid"], row["held"], len(row["steps"])), (True, 11, 25, 3))
            self.assertContains(response, self.chapter.title)
            self.assertNotContains(response, self.chapter.content)
            self.assertIn("no-store", response["Cache-Control"])
        holds["recap"].refresh_from_db()
        self.assertEqual(holds["recap"].status, "pending")
        refund(self.owner, holds["recap"])
        self.assertEqual(self.client.get(self.tasks).context["tasks"][0]["state"], "creator.partial")
        self.assertFalse(self.client.get(self.tasks, {"filter": "pending"}).context["tasks"])
        self.assertEqual(self.client.get(self.tasks, {"filter": "unknown"}).status_code, 404)
        self.assertEqual(self.client.post(self.tasks).status_code, 405)

    def test_tasks_hide_foreign_or_deleted_objects_and_never_treat_a_chat_as_a_chapter(self):
        secret = Book.objects.create(owner=self.outsider, title="私密作品")
        chapter = Chapter.objects.create(book=secret, order=1, title="隱藏標題")
        for owner, purpose, target in [
            (self.owner, "chat", self.chapter.pk), (self.owner, "chapter", chapter.pk),
            (self.outsider, "chapter", self.chapter.pk), (self.owner, "chapter", 88888),
        ]:
            CreditReservation.objects.create(
                user=owner, purpose=purpose, target_id=target, amount=10, expires_at=timezone.now() + timedelta(hours=1),
            )
        response = self.client.get(self.tasks)
        self.assertEqual(len(response.context["tasks"]), 3)
        for value in (self.chapter.title, chapter.title, secret.title, self.book.title):
            self.assertNotContains(response, value)
        self.client.logout()
        self.assertEqual(self.client.get(self.tasks).status_code, 302)

    def test_tasks_include_ideas_without_suggestions_and_limit_history(self):
        PromptIdeaBatch.objects.create(
            user=self.owner, book=self.book, estimated_credits=9, charged_credits=3, scope="global",
            status="succeeded", resource_id=self.book.pk, ideas=["機密構想"], completed_at=timezone.now(),
        )
        response = self.client.get(self.tasks)
        self.assertContains(response, self.book.title)
        self.assertNotContains(response, "機密構想")
        self.assertFalse(self.client.get(self.tasks, {"filter": "returned"}).context["tasks"])
        now = timezone.now()
        CreditReservation.objects.bulk_create([
            CreditReservation(user=self.owner, amount=1, expires_at=now, status="settled", completed_at=now, purpose="chat")
            for _ in range(40)
        ])
        self.assertEqual(len(self.client.get(self.tasks).context["tasks"]), 30)

    def test_task_window_keeps_older_pending_and_refunded_groups_complete_and_scoped(self):
        operation = uuid4()
        holds = reserve_group(
            self.owner, {"chapter": 20, "notes": 3, "recap": 2}, operation_id=operation, target_id=self.chapter.pk,
        )
        settle(self.owner, holds["chapter"], 12, "測試")
        refund(self.owner, holds["notes"])
        now = timezone.now()
        # 即使有異常匯入的同識別碼步驟，也不可混入另一位會員的金額。
        CreditReservation.objects.create(user=self.outsider, operation_id=operation, amount=55, expires_at=now, purpose="chat")
        CreditReservation.objects.bulk_create([
            CreditReservation(user=self.owner, amount=1, expires_at=now, status="settled", completed_at=now, purpose="chat")
            for _ in range(LIMIT * len(CreditReservation.Purpose) + 1)
        ])
        for tab, count in (("", LIMIT), ("pending", 1), ("returned", 1)):
            with self.assertNumQueries(1):
                rows = list(_reservations(self.owner, tab))
            self.assertEqual(len(rows), count)
            task = next(row for row in rows if row["pending"])
            self.assertEqual((task["held"], task["paid"], len(task["steps"])), (25, 12, 3))
        refund(self.owner, holds["recap"])
        self.assertFalse(list(_reservations(self.owner, "pending")))
        self.assertEqual([r["state"] for r in _reservations(self.owner, "returned")], ["creator.partial"])
        self.assertEqual(len(list(_reservations(self.owner, ""))), LIMIT)

    def test_pending_idea_stays_above_more_recent_closed_ideas(self):
        PromptIdeaBatch.objects.bulk_create([
            PromptIdeaBatch(
                user=self.owner, book=self.book, estimated_credits=6, scope="global",
                resource_id=self.book.pk, status="failed" if n else "pending", request_key=str(n),
            )
            for n in range(32)
        ])
        tasks = self.client.get(self.tasks).context["tasks"]
        self.assertEqual(len(tasks), 30)
        self.assertTrue(tasks[0]["pending"])
        self.assertFalse(tasks[1]["pending"])

    def test_estimates_use_only_own_successful_same_model_samples_and_robust_median(self):
        def record(ms, actor=None, status="succeeded", ref="test/quick"):
            AiCallLog.objects.create(
                actor=actor or self.owner, purpose="chapter_generation", model_ref=ref, status=status,
                duration_ms=ms, response_chars=1000, response_text="私密回覆",
            )
        record(20000)
        record(40000)
        record(5000, actor=self.outsider)
        record(5000, status="failed")
        record(5000, ref="test/other")
        self.assertEqual(generation_speeds(self.owner, [self.model]), {})
        record(999999)
        alias = LlmModel.objects.create(name="Other label", openrouter_id=self.model.openrouter_id)
        with self.assertNumQueries(1):
            self.assertEqual(generation_speeds(self.owner, [self.model, alias]), {self.model.pk: 40, alias.pk: 40})
        response = self.client.get(reverse("books:studio_chapter", args=[self.book.pk, self.chapter.pk]))
        self.assertNotContains(response, "私密回覆")
        self.assertEqual(response.context["studio_cfg"]["generationSpeeds"][self.model.pk], 40)

    def test_month_views_cover_leap_days_streaks_and_keep_current_goal_separate(self):
        with patch("books.story_views.timezone.localdate", return_value=date(2024, 3, 1)):
            for day, words in [(25, 150), (27, 220), (28, 200), (29, 100)]:
                WritingDay.objects.create(book=self.book, date=date(2024, 2, day), words=words, goal=100)
            WritingDay.objects.create(book=self.book, date=date(2024, 3, 1), words=70, goal=120)
            page = self.client.get(self.story, {"section": "stats", "month": "2024-02"})
            self.assertEqual(len(page.context["days"]), 29)
            self.assertEqual(page.context["longest"], 3)
            self.assertEqual(page.context["today"]["remaining"], 50)
            self.assertEqual(page.context["total"], 670)
            self.assertContains(page, "2024-03")
            origin = self.story + f"?section=stats&month=2024-02&chapter={self.chapter.pk}"
            saved = self.client.post(origin, {"action": "goal", "goal": 200})
            self.assertRedirects(saved, origin, fetch_redirect_response=False)
            self.assertContains(self.client.get(origin), f"month=2024-01&amp;chapter={self.chapter.pk}")
            for month in ("2024-04", "2024-99", "0000-01", "not-a-month"):
                self.assertEqual(self.client.get(self.story, {"section": "stats", "month": month}).status_code, 404)

    def test_graph_uses_both_directions_and_escapes_labels(self):
        origin, target = [Character.objects.create(book=self.book, name=name) for name in ("溪水", "院子")]
        for a, b in [(origin, target), (target, origin)]:
            CharacterLink.objects.create(source=a, target=b, label="<b>初遇</b>")
        response = self.client.get(self.story, {"section": "cast", "person": target.pk})
        one, two = response.context["network"]["edges"]
        self.assertNotEqual(one["y1"], two["y1"])
        self.assertContains(response, 'marker-end="url(#cast-arrow)"', count=2)
        self.assertNotContains(response, "<b>初遇</b>")
        self.assertContains(response, "&lt;b&gt;初遇&lt;/b&gt;")
