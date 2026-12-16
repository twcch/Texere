"""AI 補完長指示的邊界：完整送出，超限在預扣與模型呼叫前拒絕。"""
import json
from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from audit.models import AiCallLog
from books.models import Book, Chapter, Character, LlmModel, Prop
from books.utils import MAX_AI_INSTRUCTION_CHARS, replace_prompt_details
from core.models import SiteConfiguration
from core.texts import site_text


class PromptFillInputTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        config = SiteConfiguration.get()
        config.openrouter_api_key = "test-key"
        config.ai_log_enabled = True
        config.save()
        self.user = User.objects.create_user(
            birth_date="1990-01-01", username="long-fill-author", credits=1000,
        )
        self.model = LlmModel.objects.create(
            name="測試模型", vendor="Test", openrouter_id="test/long-fill",
            rate_per_kchars=10, is_active=True,
        )
        self.book = Book.objects.create(
            owner=self.user, title="作者書名", default_model=self.model, global_prompt="作者全局",
        )
        self.targets = [
            ("book_prompt_suggestions", self.book, "global_prompt"),
            ("prompt_suggestions", Chapter.objects.create(
                book=self.book, order=1, title="作者章名", prompt="作者章節",
            ), "prompt"),
            ("character_profile_suggestions", Character.objects.create(
                book=self.book, name="作者角色", profile="作者角色原稿",
            ), "profile"),
            ("prop_profile_suggestions", Prop.objects.create(
                book=self.book, name="作者物件", profile="作者物件原稿",
            ), "profile"),
        ]
        for _, resource, _ in self.targets:
            replace_prompt_details(resource.prompt_details, [{"label": "作者欄位", "value": "保留原稿"}])
        self.client.force_login(self.user)

    def fill(self, route, resource, instruction):
        args = [self.book.pk] if resource is self.book else [self.book.pk, resource.pk]
        return self.client.post(
            reverse(f"api:{route}", args=args),
            data=json.dumps({
                "instruction": instruction, "labels": ["畫面欄位"], "values": ["尚未儲存"],
            }),
            content_type="application/json",
        )

    def assert_unchanged(self, resource, field, before, updated_at):
        resource.refresh_from_db()
        self.assertEqual(getattr(resource, field), before)
        self.assertEqual(resource.updated_at, updated_at)
        self.assertEqual(
            list(resource.prompt_details.values_list("label", "value")), [("作者欄位", "保留原稿")],
        )

    def assert_complete_instruction(self, instruction):
        self.assertEqual(len(instruction), MAX_AI_INSTRUCTION_CHARS)
        reply = '{"fields": [{"label": "新欄位", "value": "新內容"}], "supplement": "新補充"}'

        def complete(model_id, messages, config, **kwargs):
            self.assertTrue(messages[-1]["content"].endswith("作者這次的指示：\n" + instruction))
            kwargs["record"].request_sent(payload={"model": model_id, "messages": messages})
            kwargs["record"].response_received(text=reply)
            return reply

        with patch("books.application.prompt_fill.services.complete_chat", side_effect=complete) as provider:
            for route, resource, field in self.targets:
                with self.subTest(route=route):
                    response = self.fill(route, resource, instruction)
                    self.assertEqual(response.status_code, 201)
                    resource.refresh_from_db()
                    self.assertEqual(getattr(resource, field), "新補充")
                    ai_record = AiCallLog.objects.latest("pk")
                    self.assertEqual(ai_record.status, AiCallLog.Status.SUCCEEDED)
                    self.assertTrue(
                        ai_record.request_messages[-1]["content"].endswith(instruction),
                    )
        self.assertEqual(provider.call_count, len(self.targets))

    def test_twelve_thousand_characters_keep_paragraphs_and_boundary_whitespace_for_every_scope(self):
        instruction = " \n" + "構" * (MAX_AI_INSTRUCTION_CHARS - 4) + "\n "
        self.assert_complete_instruction(instruction)

    def test_astral_unicode_uses_codepoint_count_instead_of_utf16_units_for_every_scope(self):
        instruction = "𠮷🌙" * (MAX_AI_INSTRUCTION_CHARS // 2)
        self.assert_complete_instruction(instruction)

    def test_overlong_input_rejects_before_model_reserve_audit_or_provider_and_preserves_content(self):
        instruction = "方向" * (MAX_AI_INSTRUCTION_CHARS // 2) + "尾"
        with (
            patch("books.application.prompt_fill.suggest_model_for") as model_lookup,
            patch.object(User, "reserve_credits") as reserve,
            patch("books.application.prompt_fill.set_audit_context") as audit_context,
            patch("books.application.prompt_fill.start_call") as start,
            patch("books.application.prompt_fill.services.complete_chat") as provider,
        ):
            for route, resource, field in self.targets:
                with self.subTest(route=route):
                    before, updated_at = getattr(resource, field), resource.updated_at
                    response = self.fill(route, resource, instruction)
                    self.assertEqual(response.status_code, 400)
                    self.assertEqual(response.json(), {"error": {
                        "code": "instruction_too_long",
                        "message": site_text("dialog.ai_fill_too_long", limit=MAX_AI_INSTRUCTION_CHARS),
                    }})
                    self.assert_unchanged(resource, field, before, updated_at)
            for mock in (model_lookup, reserve, audit_context, start, provider):
                mock.assert_not_called()
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 1000)
        self.assertFalse(self.user.transactions.exists())
        self.assertFalse(AiCallLog.objects.exists())

    def test_overlong_astral_unicode_is_rejected_for_every_scope(self):
        with patch("books.application.prompt_fill.services.complete_chat") as provider:
            for route, resource, _ in self.targets:
                with self.subTest(route=route):
                    response = self.fill(route, resource, "𠮷" * (MAX_AI_INSTRUCTION_CHARS + 1))
                    self.assertEqual(response.status_code, 400)
                    self.assertEqual(response.json()["error"]["code"], "instruction_too_long")
        provider.assert_not_called()
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 1000)
        self.assertFalse(self.user.transactions.exists())
        self.assertFalse(AiCallLog.objects.exists())

    def test_ownership_check_precedes_instruction_validation_for_every_scope(self):
        other = User.objects.create_user(
            birth_date="1990-01-01", username="other-long-fill-author", credits=1000,
        )
        self.client.force_login(other)
        with patch("books.application.prompt_fill.services.complete_chat") as provider:
            for route, resource, _ in self.targets:
                with self.subTest(route=route):
                    response = self.fill(route, resource, "構" * (MAX_AI_INSTRUCTION_CHARS + 1))
                    self.assertEqual(response.status_code, 404)
        provider.assert_not_called()
        other.refresh_from_db()
        self.assertEqual(other.credits, 1000)
        self.assertFalse(other.transactions.exists())
        self.assertFalse(AiCallLog.objects.exists())
