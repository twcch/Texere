"""構想建議的作者／年齡邊界、持久化重用與預扣結算。"""
import json
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.core.cache import cache
from django.db import DatabaseError, transaction
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from audit.models import ActivityLog, AiCallLog
from books.application import prompt_ideas as lifecycle
from books.idea_models import PromptIdeaAttempt, PromptIdeaBatch
from books.models import Book, Chapter, Character, Genre, LlmModel, Prop
from books.services import LlmError
from books.utils import MAX_AI_INSTRUCTION_CHARS, replace_prompt_details
from core.models import SiteConfiguration
from core.testing import lock_conflict


class PromptIdeasTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.config = SiteConfiguration.get()
        self.config.openrouter_api_key = "test-key"
        self.config.ai_log_enabled = True
        self.config.save()
        self.user = User.objects.create_user(
            birth_date="1990-01-01", username="idea-author", credits=1000,
        )
        self.model = LlmModel.objects.create(
            name="構想模型", vendor="Test", openrouter_id="test/ideas", rate_per_kchars=10,
        )
        self.book = Book.objects.create(
            owner=self.user, title="月光書店", blurb="雨夜裡保存城市記憶的書店",
            global_prompt="全書禁則：月光不能復活已死的人。", default_model=self.model,
        )
        self.previous = Chapter.objects.create(
            book=self.book, order=1, title="雨夜", status=Chapter.Status.DONE,
            prompt="林雨守護書店。", content="已發生的正文：林雨已把唯一鑰匙交給阿川。",
        )
        self.chapter = Chapter.objects.create(
            book=self.book, order=2, title="選擇", status=Chapter.Status.DONE,
            prompt="阿川要決定是否開門。", content="目前正文：阿川手握鑰匙，林雨已離開書店。",
        )
        self.character = Character.objects.create(
            book=self.book, name="林雨", summary="書店守護者", profile="林雨拒絕遺忘承諾。",
        )
        self.prop = Prop.objects.create(
            book=self.book, name="月光鑰匙", summary="唯一能開門的物件", profile="鑰匙每月只能使用一次。",
        )
        self.targets = [
            ("global", self.book, "global_prompt"), ("chapter", self.chapter, "prompt"),
            ("character", self.character, "profile"), ("prop", self.prop, "profile"),
        ]
        for _, resource, _ in self.targets:
            replace_prompt_details(resource.prompt_details, [{"label": "作者欄位", "value": "保留原始設定"}])
        self.url = reverse("api:prompt_ideas", args=[self.book.pk])
        self.client.force_login(self.user)
        self.ideas = [{
            "title": f"方向 {index}", "text": f"讓阿川沿著既有承諾做出第 {index} 種選擇。",
            "reason": f"依據月光鑰匙使用限制與第 {index} 個人物動機。",
        } for index in range(1, 6)]

    def request_ideas(self, scope="chapter", resource=None, **extra):
        resource = resource or self.chapter
        return self.client.post(self.url, {
            "scope": scope, "resource_id": resource.pk, "request_key": "auto", **extra,
        }, content_type="application/json")

    def provider(self, ideas=None, *, assert_context=False):
        raw = json.dumps({"ideas": self.ideas if ideas is None else ideas}, ensure_ascii=False)

        def complete(model_id, messages, config, **kwargs):
            if assert_context:
                sent = "\n".join(message["content"] for message in messages)
                self.assertIn(self.book.title, sent)
                self.assertIn(self.book.global_prompt, sent)
                self.assertIn(self.previous.content, sent)
                self.assertIn(self.chapter.content, sent)
            kwargs["record"].request_sent(payload={"model": model_id, "messages": messages})
            kwargs["record"].response_received(text=raw)
            return raw

        return patch("books.application.prompt_ideas.services.complete_chat", side_effect=complete)

    def assert_credit_state(self, credits, entries):
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, credits)
        self.assertEqual(self.user.transactions.count(), entries)

    def test_five_story_consistent_options_for_each_scope_do_not_modify_author_resources(self):
        originals = [(resource, field, getattr(resource, field), resource.updated_at)
                     for _, resource, field in self.targets]
        with self.provider(assert_context=True) as provider:
            for scope, resource, _ in self.targets:
                with self.subTest(scope=scope):
                    response = self.request_ideas(scope, resource)
                    self.assertEqual(response.status_code, 201)
                    body = response.json()
                    self.assertEqual(body["ideas"], self.ideas)
                    self.assertEqual(body["status"], "ready")
                    self.assertEqual(body["billing_state"], "charged")
                    self.assertFalse(body["cached"])
                    self.assertEqual(len(body["context_version"]), 64)
                    batch = PromptIdeaBatch.objects.get(scope=scope)
                    self.assertEqual(batch.status, PromptIdeaBatch.Status.SUCCEEDED)
                    self.assertEqual(batch.ideas, self.ideas)
                    self.assertEqual(batch.charged_credits, body["cost"])
        self.assertEqual(provider.call_count, 4)
        self.assertEqual(AiCallLog.objects.filter(purpose=AiCallLog.Purpose.PROMPT_IDEAS).count(), 4)
        for resource, field, before, updated_at in originals:
            resource.refresh_from_db()
            self.assertEqual((getattr(resource, field), resource.updated_at), (before, updated_at))
            self.assertEqual(list(resource.prompt_details.values_list("label", "value")), [
                ("作者欄位", "保留原始設定"),
            ])
        activity = ActivityLog.objects.filter(action="ai.prompt_ideas_requested").latest("pk")
        self.assertEqual(activity.category, ActivityLog.Category.AI)
        self.assertNotIn(self.chapter.content, json.dumps(activity.details, ensure_ascii=False))

    def test_auto_reopen_survives_cache_clear_and_disabled_ai_logs_without_second_charge(self):
        self.config.ai_log_enabled = False
        self.config.save()
        with self.provider() as provider:
            first = self.request_ideas()
            cache.clear()
            second = self.request_ideas()
        self.assertEqual((first.status_code, second.status_code), (201, 200))
        self.assertTrue(second.json()["cached"])
        self.assertEqual(second.json()["billing_state"], "charged")
        self.assertEqual(second.json()["context_version"], first.json()["context_version"])
        self.assertEqual(second.json()["balance"], first.json()["balance"])
        self.assertEqual(provider.call_count, 1)
        self.assertEqual(PromptIdeaBatch.objects.count(), 1)
        self.assert_credit_state(1000 - first.json()["cost"], 1)
        self.assertFalse(AiCallLog.objects.exists())

    def test_explicit_refresh_uuid_can_generate_once_and_its_retry_is_cached(self):
        key = str(uuid4())
        with self.provider() as provider:
            first = self.request_ideas()
            refreshed = self.request_ideas(request_key=key)
            retried = self.request_ideas(request_key=key)
        self.assertEqual((first.status_code, refreshed.status_code, retried.status_code), (201, 201, 200))
        self.assertEqual(provider.call_count, 2)
        self.assertEqual(PromptIdeaBatch.objects.count(), 2)
        self.assert_credit_state(1000 - first.json()["cost"] - refreshed.json()["cost"], 2)

    def test_changed_story_context_creates_a_new_auto_batch(self):
        with self.provider() as provider:
            first = self.request_ideas()
            self.previous.content += "阿川已在門外遇見守夜人。"
            self.previous.save(update_fields=["content", "updated_at"])
            second = self.request_ideas()
        self.assertEqual((first.status_code, second.status_code), (201, 201))
        self.assertNotEqual(first.json()["context_version"], second.json()["context_version"])
        self.assertEqual(provider.call_count, 2)

    def test_explicit_uuid_replay_keeps_its_original_batch_after_story_and_model_changes(self):
        key = str(uuid4())
        with self.provider() as provider:
            first = self.request_ideas(request_key=key)
            self.previous.content += "之後，阿川已返還鑰匙。"
            self.previous.save(update_fields=["content", "updated_at"])
            LlmModel.objects.update(is_active=False)
            second = self.request_ideas(request_key=key)
        self.assertEqual((first.status_code, second.status_code), (201, 200))
        self.assertEqual(second.json()["context_version"], first.json()["context_version"])
        self.assertEqual(provider.call_count, 1)
        self.assert_credit_state(1000 - first.json()["cost"], 1)

    def test_frozen_auto_version_replay_does_not_generate_after_context_drift(self):
        with self.provider() as provider:
            first = self.request_ideas()
            self.previous.content += "之後，阿川已返還鑰匙。"
            self.previous.save(update_fields=["content", "updated_at"])
            second = self.request_ideas(context_version=first.json()["context_version"])
            invalid = self.request_ideas(context_version="0" * 64)
        self.assertEqual((first.status_code, second.status_code, invalid.status_code), (201, 200, 400))
        self.assertEqual(second.json()["context_version"], first.json()["context_version"])
        self.assertEqual(provider.call_count, 1)
        self.assert_credit_state(1000 - first.json()["cost"], 1)

    def test_auto_attempt_replay_is_frozen_after_ambiguous_response_and_story_model_drift(self):
        attempt_key = str(uuid4())
        with self.provider() as provider:
            first = self.request_ideas(attempt_key=attempt_key)
            self.previous.content += "另一個裝置已更新後續情節。"
            self.previous.save(update_fields=["content", "updated_at"])
            LlmModel.objects.update(is_active=False)
            replay = self.request_ideas(attempt_key=attempt_key)
        self.assertEqual((first.status_code, replay.status_code), (201, 200))
        self.assertEqual(replay.json()["context_version"], first.json()["context_version"])
        self.assertEqual(provider.call_count, 1)
        self.assertEqual(PromptIdeaAttempt.objects.count(), 1)
        self.assert_credit_state(1000 - first.json()["cost"], 1)

    def test_distinct_auto_attempts_can_reuse_same_result_and_both_replay_their_original_batch(self):
        first_key, second_key = str(uuid4()), str(uuid4())
        with self.provider() as provider:
            first = self.request_ideas(attempt_key=first_key)
            second = self.request_ideas(attempt_key=second_key)
            self.previous.content += "其他章節已有新進展。"
            self.previous.save(update_fields=["content", "updated_at"])
            first_replay = self.request_ideas(attempt_key=first_key)
            second_replay = self.request_ideas(attempt_key=second_key)
        self.assertEqual((first.status_code, second.status_code, first_replay.status_code, second_replay.status_code), (
            201, 200, 200, 200,
        ))
        self.assertEqual(provider.call_count, 1)
        self.assertEqual(PromptIdeaBatch.objects.count(), 1)
        self.assertEqual(PromptIdeaAttempt.objects.count(), 2)
        self.assert_credit_state(1000 - first.json()["cost"], 1)

    def test_attempt_key_cannot_be_rebound_to_other_target_scope_book_or_request_key(self):
        attempt_key = str(uuid4())
        with self.provider() as provider:
            self.request_ideas(attempt_key=attempt_key)
            for scope, resource, _ in self.targets:
                if scope == "chapter":
                    continue
                self.assertEqual(self.request_ideas(scope, resource, attempt_key=attempt_key).status_code, 400)
            self.assertEqual(self.request_ideas(attempt_key=attempt_key, request_key=str(uuid4())).status_code, 400)
            other_book = Book.objects.create(owner=self.user, title="同作者的另一部作品")
            other_chapter = Chapter.objects.create(book=other_book, order=1)
            response = self.client.post(reverse("api:prompt_ideas", args=[other_book.pk]), {
                "scope": "chapter", "resource_id": other_chapter.pk, "attempt_key": attempt_key,
            }, content_type="application/json")
            self.assertEqual(response.status_code, 400)
        self.assertEqual(provider.call_count, 1)
        self.assertEqual(PromptIdeaBatch.objects.count(), 1)

    def test_recovery_refunds_abandoned_batches_after_story_change_and_even_after_book_deletion(self):
        self.assertTrue(self.user.reserve_credits(36))
        for number in (1, 2):
            batch = PromptIdeaBatch.objects.create(
                user=self.user, book=self.book if number == 1 else None, scope="chapter",
                resource_id=self.chapter.pk, context_hash=str(number) * 64, estimated_credits=18,
                model_ref=self.model.openrouter_id, model_name=self.model.name,
            )
            PromptIdeaBatch.objects.filter(pk=batch.pk).update(
                started_at=timezone.now() - lifecycle.IDEA_LEASE - timedelta(seconds=1),
            )
        self.previous.content += "故事已更改，舊脈絡不再會被讀取。"
        self.previous.save(update_fields=["content", "updated_at"])
        self.assertEqual(lifecycle.recover_stale_idea_batches(self.user), 2)
        self.assertEqual(lifecycle.recover_stale_idea_batches(self.user), 0)
        self.assert_credit_state(1000, 0)
        self.assertEqual(PromptIdeaBatch.objects.filter(status="failed").count(), 2)

    def test_recovery_is_owner_bound_limited_and_keeps_active_reservation(self):
        other = User.objects.create_user(birth_date="1990-01-01", username="other-abandoned-author", credits=1000)
        self.assertTrue(self.user.reserve_credits(54))
        self.assertTrue(other.reserve_credits(18))
        for number, user in ((1, self.user), (2, self.user), (3, self.user), (4, other)):
            batch = PromptIdeaBatch.objects.create(
                user=user, book=self.book, scope="chapter", resource_id=self.chapter.pk,
                context_hash=str(number) * 64, estimated_credits=18,
                model_ref=self.model.openrouter_id, model_name=self.model.name,
            )
            if number != 3:
                PromptIdeaBatch.objects.filter(pk=batch.pk).update(
                    started_at=timezone.now() - lifecycle.IDEA_LEASE - timedelta(seconds=1),
                )
        self.assertEqual(lifecycle.recover_stale_idea_batches(self.user, limit=1), 1)
        self.assertEqual(lifecycle.recover_stale_idea_batches(self.user), 1)
        self.assert_credit_state(982, 0)
        self.assertEqual(PromptIdeaBatch.objects.filter(user=self.user, status="pending").count(), 1)
        self.assertEqual(PromptIdeaBatch.objects.filter(user=other, status="pending").count(), 1)
        other.refresh_from_db()
        self.assertEqual(other.credits, 982)

    def test_overlong_or_malformed_requests_reject_before_reserve_or_provider(self):
        with patch.object(User, "reserve_credits") as reserve, self.provider() as provider:
            for extra in (
                {"instruction": "字" * (MAX_AI_INSTRUCTION_CHARS + 1)},
                {"instruction": ["不是文字"]}, {"request_key": "not-a-uuid"}, {"scope": "other"},
                {"context_version": "not-a-version"}, {"context_version": "0" * 64},
                {"attempt_key": "bad-attempt"}, {"attempt_key": "auto"},
            ):
                with self.subTest(extra=str(extra)[:60]):
                    response = self.request_ideas(**extra)
                    self.assertEqual(response.status_code, 400)
                    self.assertEqual(response.json()["error"]["billing_state"], "not_charged")
        reserve.assert_not_called()
        provider.assert_not_called()
        self.assertFalse(PromptIdeaBatch.objects.exists())
        self.assert_credit_state(1000, 0)

    def test_maximum_instruction_is_forwarded_exactly_including_astral_unicode_and_whitespace(self):
        instruction = " \n" + "𠮷" * (MAX_AI_INSTRUCTION_CHARS - 4) + "\n "
        with self.provider() as provider:
            response = self.request_ideas(instruction=instruction)
        self.assertEqual(response.status_code, 201)
        self.assertIn(instruction, "\n".join(message["content"] for message in provider.call_args.args[1]))

    def test_other_author_missing_target_and_underage_owner_cannot_read_or_start_batches(self):
        with self.provider() as provider:
            self.request_ideas()
            other = User.objects.create_user(birth_date="1990-01-01", username="other-idea-author", credits=1000)
            self.client.force_login(other)
            for scope, resource, _ in self.targets:
                self.assertEqual(self.request_ideas(scope, resource).status_code, 404)
            self.client.force_login(self.user)
            foreign_book = Book.objects.create(owner=other, title="其他作品")
            foreign = Chapter.objects.create(book=foreign_book, order=1)
            self.assertEqual(self.request_ideas(resource=foreign).status_code, 404)
            self.book.genre = Genre.objects.create(name="受限構想", is_age_restricted=True)
            self.book.save(update_fields=["genre"])
            User.objects.filter(pk=self.user.pk).update(birth_date="2015-01-01")
            for scope, resource, _ in self.targets:
                self.assertEqual(self.request_ideas(scope, resource).status_code, 403)
        self.assertEqual(provider.call_count, 1)
        self.assertEqual(PromptIdeaBatch.objects.count(), 1)

    def test_login_post_and_csrf_are_required(self):
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.user)
        self.assertEqual(strict.post(self.url, {}, content_type="application/json").status_code, 403)
        self.assertEqual(self.client.get(self.url).status_code, 405)
        self.client.logout()
        self.assertEqual(self.request_ideas().status_code, 302)
        self.assertFalse(PromptIdeaBatch.objects.exists())

    def test_insufficient_balance_does_not_leave_pending_receipt_or_call_log(self):
        User.objects.filter(pk=self.user.pk).update(credits=0)
        with self.provider() as provider:
            response = self.request_ideas()
            self.assertEqual(response.status_code, 402)
            self.assertEqual(response.json()["error"]["billing_state"], "not_charged")
        provider.assert_not_called()
        self.assertFalse(PromptIdeaBatch.objects.exists())
        self.assertFalse(AiCallLog.objects.exists())
        self.assert_credit_state(0, 0)

    def test_missing_provider_key_is_not_charged_and_does_not_reserve(self):
        self.config.openrouter_api_key = ""
        self.config.save()
        with patch.object(User, "reserve_credits") as reserve, self.provider() as provider:
            response = self.request_ideas()
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["code"], "no_api_key")
        self.assertEqual(response.json()["error"]["billing_state"], "not_charged")
        reserve.assert_not_called()
        provider.assert_not_called()
        self.assertFalse(PromptIdeaBatch.objects.exists())
        self.assert_credit_state(1000, 0)

    def test_missing_model_is_not_charged_and_does_not_reserve(self):
        LlmModel.objects.update(is_active=False)
        with patch.object(User, "reserve_credits") as reserve, self.provider() as provider:
            response = self.request_ideas()
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["code"], "no_model")
        self.assertEqual(response.json()["error"]["billing_state"], "not_charged")
        reserve.assert_not_called()
        provider.assert_not_called()
        self.assertFalse(PromptIdeaBatch.objects.exists())
        self.assert_credit_state(1000, 0)

    def test_database_busy_never_asserts_refund_without_confirmed_receipt(self):
        with patch.object(lifecycle, "_claim", side_effect=lock_conflict()):
            response = self.request_ideas()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error"]["billing_state"], "unknown")
        self.assertFalse(PromptIdeaBatch.objects.exists())
        self.assert_credit_state(1000, 0)

    def test_empty_or_malformed_model_reply_refunds_and_reopen_does_not_automatically_retry(self):
        for raw in ("不是 JSON", '{"ideas": []}'):
            with patch("books.application.prompt_ideas.services.complete_chat", return_value=raw) as provider:
                key = str(uuid4())
                first = self.request_ideas(request_key=key)
                second = self.request_ideas(request_key=key)
            self.assertEqual((first.status_code, second.status_code), (502, 502))
            self.assertEqual(first.json()["error"]["billing_state"], "refunded")
            self.assertEqual(second.json()["error"]["billing_state"], "refunded")
            self.assertEqual(provider.call_count, 1)
            batch = PromptIdeaBatch.objects.get(request_key=key)
            self.assertEqual((batch.status, batch.ideas, batch.charged_credits), ("failed", [], 0))
            self.assert_credit_state(1000, 0)

    def test_provider_failure_refunds_once_and_remains_terminal_for_same_batch(self):
        error = LlmError("供應商未完成", text_key="ideas.failed")
        with patch("books.application.prompt_ideas.services.complete_chat", side_effect=error) as provider:
            self.assertEqual(self.request_ideas().status_code, 502)
            self.assertEqual(self.request_ideas().status_code, 502)
        self.assertEqual(provider.call_count, 1)
        self.assert_credit_state(1000, 0)

    def test_charge_is_capped_at_shared_estimate_and_zero_rate_still_costs_one_credit(self):
        long_ideas = [{
            "title": f"方向 {index}", "text": "情節" * 150 + str(index), "reason": "人物動機" * 20,
        } for index in range(1, 6)]
        with self.provider(long_ideas):
            response = self.request_ideas()
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["cost"], self.model.estimate_cost(lifecycle.IDEA_ESTIMATE_CHARS))
        self.model.rate_per_kchars = 0
        self.model.save(update_fields=["rate_per_kchars"])
        with self.provider():
            free_rate = self.request_ideas(request_key=str(uuid4()))
        self.assertEqual(free_rate.status_code, 201)
        self.assertEqual(free_rate.json()["cost"], 1)

    def test_settlement_failure_rolls_back_ready_result_and_refunds_reservation_once(self):
        settle = User.settle_credits

        def settle_then_fail(user, reserved, cost, *args):
            settle(user, reserved, cost, *args)
            if cost:
                raise DatabaseError("ledger failed")

        with self.provider(), patch.object(User, "settle_credits", settle_then_fail):
            response = self.request_ideas()
        self.assertEqual(response.status_code, 502)
        batch = PromptIdeaBatch.objects.get()
        self.assertEqual((batch.status, batch.ideas, batch.charged_credits), ("failed", [], 0))
        self.assert_credit_state(1000, 0)

    def test_failed_result_write_refunds_without_successful_charge(self):
        finish = lifecycle._finish

        def write_then_fail(user, batch, ideas, cost, scope):
            with transaction.atomic():
                finish(user, batch, ideas, cost, scope)
                raise DatabaseError("result write failed")

        with self.provider(), patch.object(lifecycle, "_finish", side_effect=write_then_fail):
            response = self.request_ideas()
        self.assertEqual(response.status_code, 502)
        self.assert_credit_state(1000, 0)
        batch = PromptIdeaBatch.objects.get()
        self.assertEqual((batch.status, batch.ideas), ("failed", []))

    def test_nested_pending_request_then_expiry_refunds_once_and_late_result_cannot_charge(self):
        raw = json.dumps({"ideas": self.ideas})

        def complete(*args, **kwargs):
            pending = self.request_ideas()
            self.assertEqual(pending.status_code, 202)
            self.assertEqual(pending.json()["ideas"], [])
            self.assertEqual(pending.json()["billing_state"], "reserved")
            batch = PromptIdeaBatch.objects.get()
            PromptIdeaBatch.objects.filter(pk=batch.pk).update(
                started_at=timezone.now() - lifecycle.IDEA_LEASE - timedelta(seconds=1),
            )
            self.assertEqual(self.request_ideas().json()["error"]["code"], "ideas_expired")
            self.assertEqual(self.request_ideas().json()["error"]["code"], "ideas_expired")
            return raw

        with patch("books.application.prompt_ideas.services.complete_chat", side_effect=complete) as provider:
            response = self.request_ideas()
        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json()["error"]["billing_state"], "refunded")
        self.assertEqual(provider.call_count, 1)
        self.assert_credit_state(1000, 0)
        self.assertEqual(PromptIdeaBatch.objects.get().status, "failed")

    def test_book_deletion_during_provider_does_not_discard_refund_receipt(self):
        raw = json.dumps({"ideas": self.ideas})

        def complete(*args, **kwargs):
            self.book.delete()
            return raw

        with patch("books.application.prompt_ideas.services.complete_chat", side_effect=complete):
            response = self.request_ideas()
        self.assertEqual(response.status_code, 502)
        self.assert_credit_state(1000, 0)
        batch = PromptIdeaBatch.objects.get()
        self.assertIsNone(batch.book_id)
        self.assertEqual(batch.status, "failed")
