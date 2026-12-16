"""兩條資料庫連線同時自動取得構想，只能預扣與呼叫模型一次。"""
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier, Event, get_ident
from unittest.mock import patch

from django.core.cache import cache
from django.db import connections
from django.test import RequestFactory, TransactionTestCase
from django.utils import timezone

from accounts.models import User
from books.application import prompt_ideas as lifecycle
from books.endpoints.ideas import prompt_ideas
from books.idea_models import PromptIdeaBatch
from books.models import Book, Chapter, LlmModel
from core.models import SiteConfiguration, SiteText, SystemPrompt


class PromptIdeasConcurrencyTests(TransactionTestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        config = SiteConfiguration.get()
        config.openrouter_api_key = "test-key"
        config.ai_log_enabled = False
        config.save()
        SiteText.all_texts()
        SystemPrompt.all_prompts()
        self.user = User.objects.create_user(
            birth_date="1990-01-01", username="concurrent-idea-author", credits=1000,
        )
        self.model = LlmModel.objects.create(
            name="構想模型", vendor="Test", openrouter_id="test/concurrent-ideas", rate_per_kchars=10,
        )
        self.book = Book.objects.create(owner=self.user, title="並行構想", default_model=self.model)
        self.chapter = Chapter.objects.create(book=self.book, order=1, title="第一章")
        self.raw = json.dumps({"ideas": [{
            "title": f"構想 {number}", "text": f"本章的第 {number} 種劇情方向。", "reason": f"第 {number} 種人物動機。",
        } for number in range(1, 6)]})

    def _request(self, **extra):
        request = RequestFactory().post("/api/ideas/", {
            "scope": "chapter", "resource_id": self.chapter.pk, "request_key": "auto",
            **extra,
        }, content_type="application/json")
        request.user = User.objects.get(pk=self.user.pk)
        return prompt_ideas(request, self.book.pk)

    def test_simultaneous_auto_requests_replay_one_receipt_and_only_one_provider_call(self):
        self._race()

    def test_same_attempt_with_distinct_inflight_contexts_binds_one_batch_and_one_reservation(self):
        from uuid import uuid4
        build = lifecycle.build_idea_messages

        def distinct_context(*args, **kwargs):
            messages = build(*args, **kwargs)
            messages[-1]["content"] += f"\n並行脈絡版本 {get_ident()}"
            return messages

        with patch.object(lifecycle, "build_idea_messages", side_effect=distinct_context):
            self._race(attempt_key=str(uuid4()))

    def _race(self, **payload):
        ready = Barrier(2, timeout=10)
        contender_done = Event()
        claim = lifecycle._claim

        def synchronized_claim(*args, **kwargs):
            ready.wait()
            return claim(*args, **kwargs)

        def complete(*args, **kwargs):
            self.assertTrue(contender_done.wait(timeout=10), "重複請求必須完成，不能發送另一個模型呼叫。")
            return self.raw

        def worker():
            db = connections["default"]
            try:
                db.ensure_connection()
                response = self._request(**payload)
                if response.status_code != 201:
                    contender_done.set()
                return response.status_code, id(db.connection)
            finally:
                db.close()

        with patch.object(lifecycle, "_claim", side_effect=synchronized_claim), patch(
            "books.application.prompt_ideas.services.complete_chat", side_effect=complete,
        ) as provider:
            with ThreadPoolExecutor(max_workers=2) as executor:
                outcomes = [future.result(timeout=15) for future in [executor.submit(worker), executor.submit(worker)]]
        self.assertEqual(len({connection_id for _, connection_id in outcomes}), 2)
        # 後到的請求等先到的提交，再由唯一約束認出同一批；不會兩邊都落空。
        self.assertCountEqual([status for status, _ in outcomes], [201, 202])
        self.assertEqual(provider.call_count, 1)
        batch = PromptIdeaBatch.objects.get()
        self.assertEqual(batch.status, "succeeded")
        with patch("books.application.prompt_ideas.services.complete_chat") as replay_provider:
            self.assertEqual(self._request(**payload).status_code, 200)
        replay_provider.assert_not_called()
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 1000 - batch.charged_credits)
        self.assertEqual(list(self.user.transactions.values_list("delta", flat=True)), [-batch.charged_credits])

    def test_simultaneous_expired_replays_refund_one_reservation_once(self):
        self.assertTrue(self.user.reserve_credits(18))
        batch = PromptIdeaBatch.objects.create(
            user=self.user, book=self.book, scope="chapter", resource_id=self.chapter.pk,
            context_hash="0" * 64, estimated_credits=18, model_ref=self.model.openrouter_id,
            model_name=self.model.name,
        )
        PromptIdeaBatch.objects.filter(pk=batch.pk).update(
            started_at=timezone.now() - lifecycle.IDEA_LEASE - timedelta(seconds=1),
        )
        ready = Barrier(2, timeout=10)

        def worker():
            db = connections["default"]
            try:
                user = User.objects.get(pk=self.user.pk)
                receipt = PromptIdeaBatch.objects.get(pk=batch.pk)
                ready.wait()
                return lifecycle._replay(user, receipt).status_code
            finally:
                db.close()

        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = [future.result(timeout=15) for future in [executor.submit(worker), executor.submit(worker)]]
        self.assertEqual(outcomes, [502, 502])
        self.assertEqual(lifecycle._replay(self.user, PromptIdeaBatch.objects.get(pk=batch.pk)).status_code, 502)
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 1000)
        self.assertFalse(self.user.transactions.exists())
        self.assertEqual(PromptIdeaBatch.objects.get(pk=batch.pk).status, "failed")
