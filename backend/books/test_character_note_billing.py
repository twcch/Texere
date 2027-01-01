"""角色進程檢查的獨立預扣結算：有效空結果也付費，失敗保留正文與作者註記。"""
import json
from unittest.mock import patch

from django.core.cache import cache
from django.db import DatabaseError
from django.test import RequestFactory, TestCase

from accounts.models import User
from accounts.reservations import reserve
from audit.models import ActivityLog, AiCallLog
from books.application.character_notes import (
    CHARACTER_AI_NOTES_ESTIMATE_CHARS,
    _append_character_ai_note,
    update_character_ai_notes,
)
from books.models import Book, Chapter, Character, LlmModel
from books.services import LlmError
from books.utils import MAX_CHARACTER_AI_NOTES_CHARS, count_chars
from core.models import SiteConfiguration


class CharacterNoteBillingTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user(
            username="paid-character-notes", birth_date="1990-01-01", credits=1000,
        )
        self.model = LlmModel.objects.create(
            name="註記計費模型", vendor="Test", openrouter_id="test/paid-notes", rate_per_kchars=10,
        )
        self.config = SiteConfiguration.get()
        self.config.openrouter_api_key = "test-key"
        self.config.ai_log_enabled = True
        self.config.save()
        self.book = Book.objects.create(owner=self.user, title="密函", default_model=self.model)
        self.chapter = Chapter.objects.create(
            book=self.book, order=1, title="交付", status=Chapter.Status.DONE,
            content="正文已完成，不應被註記失敗改動。", word_count=18, model_used=self.model,
        )
        self.lead = Character.objects.create(book=self.book, name="林莎", ai_notes="作者原始註記。")
        self.side = Character.objects.create(book=self.book, name="陳慧瑩", ai_notes="另一位角色的原稿。")
        self.request = RequestFactory().post("/api/generations/")
        self.request.user = self.user
        self.reserved = self.model.estimate_cost(CHARACTER_AI_NOTES_ESTIMATE_CHARS)

        self.hold = None

    def reserve(self):
        self.hold = reserve(self.user, self.reserved, "notes", target_id=self.chapter.pk)
        self.assertIsNotNone(self.hold)

    def provider(self, payload):
        raw = json.dumps(payload, ensure_ascii=False)

        def complete(model_id, messages, config, **kwargs):
            kwargs["record"].request_sent(payload={"model": model_id, "messages": messages})
            kwargs["record"].response_received(text=raw)
            return raw

        return patch("books.application.character_notes.services.complete_chat", side_effect=complete)

    def update(self, *, user=None, chapter=None, characters=None, reserved=None):
        return update_character_ai_notes(
            self.request, user or self.user, self.book, chapter or self.chapter, self.model, self.config,
            [self.lead, self.side] if characters is None else characters,
            hold=self.hold if reserved is None else reserved,
        )

    def assert_charge(self, cost):
        self.user.refresh_from_db(fields=["credits"])
        self.assertEqual(self.user.credits, 1000 - cost)
        self.assertEqual(list(self.user.transactions.values_list("delta", flat=True)), [-cost] if cost else [])
        if cost:
            self.assertEqual(self.user.transactions.get().model_name, self.model.name)

    def assert_body_preserved(self):
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.content, "正文已完成，不應被註記失敗改動。")
        self.assertEqual((self.chapter.status, self.chapter.word_count), (Chapter.Status.DONE, 18))

    def assert_original_notes(self):
        self.lead.refresh_from_db()
        self.side.refresh_from_db()
        self.assertEqual(self.lead.ai_notes, "作者原始註記。")
        self.assertEqual(self.side.ai_notes, "另一位角色的原稿。")

    def test_valid_notes_commit_with_member_charge_and_matching_audit(self):
        note = "已把密函交給陳慧瑩。"
        self.reserve()
        with self.provider({"updates": [{"character_id": self.lead.pk, "note": note}]}) as provider, patch.object(
            User, "reserve_credits",
        ) as second_reserve:
            updates, warning, cost = self.update()
        expected = min(self.model.cost_for_chars(count_chars(note)), self.reserved)
        self.assertEqual((warning, cost), ("", expected))
        self.assertEqual([item["id"] for item in updates], [self.lead.pk])
        self.lead.refresh_from_db()
        self.assertIn("作者原始註記。", self.lead.ai_notes)
        self.assertIn(note, self.lead.ai_notes)
        self.assert_charge(expected)
        self.assert_body_preserved()
        provider.assert_called_once()
        second_reserve.assert_not_called()
        record = AiCallLog.objects.get(purpose=AiCallLog.Purpose.CHARACTER_AI_NOTES)
        self.assertEqual((record.actor_id, record.estimated_credits, record.charged_credits), (
            self.user.pk, self.reserved, expected,
        ))
        self.assertEqual(record.status, AiCallLog.Status.SUCCEEDED)
        event = ActivityLog.objects.get(action="ai.character_ai_notes_updated")
        self.assertEqual((event.actor_id, event.details["charged_credits"]), (self.user.pk, expected))

    def test_valid_empty_updates_are_a_paid_check(self):
        self.reserve()
        with self.provider({"updates": []}):
            self.assertEqual(self.update(), ([], "", 1))
        self.assert_original_notes()
        self.assert_charge(1)
        record = AiCallLog.objects.get()
        self.assertEqual((record.status, record.charged_credits), (AiCallLog.Status.SUCCEEDED, 1))

    def test_duplicate_or_full_note_field_still_charges_for_the_completed_check(self):
        note = "已交出密函。"
        existing, _ = _append_character_ai_note("", self.chapter, note)
        Character.objects.filter(pk=self.lead.pk).update(ai_notes=existing)
        Character.objects.filter(pk=self.side.pk).update(ai_notes="滿" * MAX_CHARACTER_AI_NOTES_CHARS)
        self.reserve()
        with self.provider({"updates": [
            {"character_id": self.lead.pk, "note": note},
            {"character_id": self.side.pk, "note": "新的進程。"},
        ]}):
            updates, warning, cost = self.update()
        self.assertEqual((updates, warning), ([], ""))
        self.assertGreaterEqual(cost, 1)
        self.assert_charge(cost)
        self.lead.refresh_from_db()
        self.side.refresh_from_db()
        self.assertEqual(self.lead.ai_notes, existing)
        self.assertEqual(self.side.ai_notes, "滿" * MAX_CHARACTER_AI_NOTES_CHARS)

    def test_long_notes_are_capped_at_reserved_credits(self):
        self.reserve()
        with self.provider({"updates": [
            {"character_id": self.lead.pk, "note": "密函的事實。" * 300},
            {"character_id": self.side.pk, "note": "已接收情報。" * 300},
        ]}):
            _, warning, cost = self.update()
        self.assertEqual((warning, cost), ("", self.reserved))
        self.assert_charge(self.reserved)

    def test_zero_rate_still_charges_one_credit(self):
        self.model.rate_per_kchars = 0
        self.model.save(update_fields=["rate_per_kchars"])
        self.reserved = self.model.estimate_cost(CHARACTER_AI_NOTES_ESTIMATE_CHARS)
        self.reserve()
        with self.provider({"updates": []}):
            self.assertEqual(self.update(), ([], "", 1))
        self.assert_charge(1)

    def test_provider_failure_refunds_notes_once_and_preserves_body(self):
        self.reserve()
        settle = User.settle_credits
        with patch("books.application.character_notes.services.complete_chat", side_effect=LlmError("模型失敗")):
            with patch.object(User, "settle_credits", autospec=True, side_effect=settle) as settlement:
                updates, warning, cost = self.update()
        self.assertEqual((updates, cost), ([], 0))
        self.assertTrue(warning)
        settlement.assert_called_once_with(self.user, self.reserved, 0, "")
        self.assert_charge(0)
        self.assert_original_notes()
        self.assert_body_preserved()
        self.assertEqual((AiCallLog.objects.get().status, AiCallLog.objects.get().charged_credits), ("failed", 0))
        event = ActivityLog.objects.get(action="ai.character_ai_notes_update_failed")
        self.assertEqual((event.succeeded, event.details["charged_credits"]), (False, 0))

    def test_invalid_reply_refunds_without_applying_notes(self):
        self.reserve()
        with self.provider({"updates": "形狀錯誤"}):
            updates, warning, cost = self.update()
        self.assertEqual((updates, cost), ([], 0))
        self.assertTrue(warning)
        self.assert_charge(0)
        self.assert_original_notes()
        self.assert_body_preserved()

    def test_ledger_failure_rolls_back_all_notes_before_refunding(self):
        self.reserve()
        settle = User.settle_credits
        attempted_costs = []

        def settle_then_fail(user, reserved, actual_cost, *args):
            attempted_costs.append(actual_cost)
            settle(user, reserved, actual_cost, *args)
            if actual_cost:
                raise DatabaseError("註記帳本寫入失敗")

        with self.provider({"updates": [
            {"character_id": self.lead.pk, "note": "已交付密函。"},
            {"character_id": self.side.pk, "note": "已取得密函。"},
        ]}), patch.object(User, "settle_credits", settle_then_fail):
            updates, warning, cost = self.update()
        self.assertEqual((updates, cost), ([], 0))
        self.assertTrue(warning)
        self.assertGreater(attempted_costs[0], 0)
        self.assertEqual(attempted_costs[1:], [0])
        self.assert_charge(0)
        self.assert_original_notes()
        self.assert_body_preserved()

    def test_second_note_write_failure_rolls_back_first_note_and_refunds(self):
        self.reserve()
        save = Character.save

        def save_then_fail(character, *args, **kwargs):
            save(character, *args, **kwargs)
            if character.pk == self.side.pk:
                raise DatabaseError("第二位角色寫入失敗")

        with self.provider({"updates": [
            {"character_id": self.lead.pk, "note": "已交付密函。"},
            {"character_id": self.side.pk, "note": "已取得密函。"},
        ]}), patch.object(Character, "save", save_then_fail):
            updates, warning, cost = self.update()
        self.assertEqual((updates, cost), ([], 0))
        self.assertTrue(warning)
        self.assert_charge(0)
        self.assert_original_notes()
        self.assert_body_preserved()

    def test_author_edit_during_call_is_preserved_and_appended_note_is_paid(self):
        self.reserve()

        def complete(*args, **kwargs):
            Character.objects.filter(pk=self.lead.pk).update(ai_notes="作者最新編輯。")
            return json.dumps({"updates": [{"character_id": self.lead.pk, "note": "已交付密函。"}]})

        with patch("books.application.character_notes.services.complete_chat", side_effect=complete):
            _, warning, cost = self.update()
        self.assertEqual(warning, "")
        self.lead.refresh_from_db()
        self.assertTrue(self.lead.ai_notes.startswith("作者最新編輯。"))
        self.assertIn("已交付密函。", self.lead.ai_notes)
        self.assert_charge(cost)

    def test_invalid_prepaid_amount_never_calls_or_changes_credit_state(self):
        with patch("books.application.character_notes.services.complete_chat") as provider:
            for reserved in (0, -1, 10, True, "10", 1.5):
                with self.subTest(reserved=reserved), self.assertRaises(ValueError):
                    self.update(reserved=reserved)
            with self.assertRaises(TypeError):
                update_character_ai_notes(
                    self.request, self.user, self.book, self.chapter, self.model, self.config, [self.lead],
                )
        provider.assert_not_called()
        self.assert_charge(0)
        self.assertFalse(AiCallLog.objects.exists())

    def test_non_author_empty_roster_and_foreign_resources_are_rejected_before_call(self):
        other = User.objects.create_user(username="other-note-author", birth_date="1990-01-01", credits=1000)
        foreign = Book.objects.create(owner=other, title="其他作品")
        character = Character.objects.create(book=foreign, name="其他角色")
        chapter = Chapter.objects.create(book=foreign, order=1, title="其他章節")
        with patch("books.application.character_notes.services.complete_chat") as provider:
            for kwargs in (
                {"user": other}, {"characters": []}, {"characters": [character]}, {"chapter": chapter},
            ):
                with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                    self.update(**kwargs)
        provider.assert_not_called()
        self.assert_charge(0)
        other.refresh_from_db()
        self.assertEqual(other.credits, 1000)
        self.assertFalse(AiCallLog.objects.exists())

    def test_disabled_ai_logging_does_not_disable_billing(self):
        self.config.ai_log_enabled = False
        self.config.save()
        self.reserve()
        with self.provider({"updates": []}):
            self.assertEqual(self.update(), ([], "", 1))
        self.assert_charge(1)
        self.assertFalse(AiCallLog.objects.exists())
