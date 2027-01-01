"""四種補完端點共用的對外契約；策略重構不能改變帳務或作者內容。"""
import json
from unittest.mock import patch

from django.core.cache import cache
from django.db import DatabaseError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import CreditReservation, User
from accounts.reservations import recover_expired
from audit.models import AiCallLog
from books.application.fill_targets import PromptFillTarget
from books.experience_models import SettingChange
from books.field_versions import field_versions
from books.models import Book, Chapter, Character, LlmModel, Prop
from books.utils import SUGGEST_ESTIMATE_CHARS, replace_prompt_details
from core.models import SiteConfiguration
from core.texts import site_text


class PromptFillLifecycleTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.config = SiteConfiguration.get()
        self.config.openrouter_api_key = "test-key"
        self.config.ai_log_enabled = True
        self.config.save()
        self.user = User.objects.create_user(birth_date="1990-01-01", username="fill-lifecycle", credits=1000)
        self.model = LlmModel.objects.create(
            name="測試模型", vendor="Test", openrouter_id="test/fill",
            rate_per_kchars=10, is_active=True,
        )
        self.book = Book.objects.create(
            owner=self.user, title="作者書名", default_model=self.model, global_prompt="作者全局",
        )
        chapter = Chapter.objects.create(
            book=self.book, order=1, title="作者章名", prompt="作者章節",
        )
        character = Character.objects.create(
            book=self.book, name="作者角色名", summary="作者角色摘要", profile="作者角色",
        )
        prop = Prop.objects.create(
            book=self.book, name="作者物件名", summary="作者物件摘要", profile="作者物件",
        )
        self.targets = [
            ("book_prompt_suggestions", self.book, "global_prompt", AiCallLog.Purpose.BOOK_PROMPT_FILL),
            ("prompt_suggestions", chapter, "prompt", AiCallLog.Purpose.CHAPTER_PROMPT_FILL),
            ("character_profile_suggestions", character, "profile", AiCallLog.Purpose.CHARACTER_PROMPT_FILL),
            ("prop_profile_suggestions", prop, "profile", AiCallLog.Purpose.PROP_PROMPT_FILL),
        ]
        for _, resource, _, _ in self.targets:
            replace_prompt_details(resource.prompt_details, [{"label": "作者欄位", "value": "保留原稿"}])
        self.client.force_login(self.user)

    def fill(self, route, resource, **options):
        args = [self.book.pk] if resource is self.book else [self.book.pk, resource.pk]
        return self.client.post(
            reverse(f"api:{route}", args=args),
            data=json.dumps({"instruction": "請補完", "labels": ["畫面欄位"], "values": ["尚未儲存"], **options}),
            content_type="application/json",
        )

    def assert_original(self, resource, field, before):
        resource.refresh_from_db()
        self.assertEqual(getattr(resource, field), before)
        self.assertEqual(
            list(resource.prompt_details.values_list("label", "value")), [("作者欄位", "保留原稿")],
        )

    def provider_reply(self, raw):
        def complete(model_id, messages, config, **kwargs):
            kwargs["record"].request_sent(payload={"model": model_id, "messages": messages})
            kwargs["record"].response_received(text=raw)
            return raw

        return patch("books.services.complete_chat", side_effect=complete)

    def test_stale_settings_fail_before_billing_and_provider(self):
        with patch("books.services.complete_chat") as provider:
            for route, resource, field, _ in self.targets:
                with self.subTest(route=route):
                    versions = field_versions(resource, ("prompt_details", field))
                    resource.prompt_details.update(value="新的設定")
                    response = self.fill(route, resource, expected_versions=versions)
                    self.assertEqual(response.status_code, 409)
                    error = response.json()["error"]
                    self.assertEqual(error["code"], "field_conflict")
                    self.assertEqual(error["current_values"]["prompt_details"][0]["value"], "新的設定")
        provider.assert_not_called()
        self.assertFalse(CreditReservation.objects.exists())
        self.assertFalse(AiCallLog.objects.exists())

    def test_settings_changed_while_waiting_are_preserved_and_refunded(self):
        for route, resource, field, _ in self.targets:
            with self.subTest(route=route):
                def update_while_waiting(*args, **kwargs):
                    type(resource).objects.filter(pk=resource.pk).update(**{field: "其他分頁"})
                    return '{"supplement": "不能覆蓋"}'

                with patch("books.services.complete_chat", side_effect=update_while_waiting):
                    response = self.fill(route, resource)
                self.assertEqual(response.status_code, 409)
                self.assertEqual(response.json()["error"]["current_values"][field], "其他分頁")
                self.assert_original(resource, field, "其他分頁")
                self.user.refresh_from_db()
                self.assertEqual(self.user.credits, 1000)
        self.assertEqual(CreditReservation.objects.filter(status=CreditReservation.Status.REFUNDED).count(), 4)
        self.assertFalse(self.user.transactions.exists())
        self.assertFalse(SettingChange.objects.exists())

    def test_versioned_fill_returns_only_versions_written_including_ai_naming(self):
        route, resource, field, _ = self.targets[2]
        resource.name = site_text("character.untitled")
        resource.save(update_fields=["name"])
        versions = field_versions(resource, ("prompt_details", field, "name", "summary"))
        with self.provider_reply('{"name": "新名", "summary": "不應改寫摘要", "supplement": "新設定"}'):
            response = self.fill(route, resource, expected_versions=versions)
        self.assertEqual(response.status_code, 201)
        resource.refresh_from_db()
        written = field_versions(resource, ("prompt_details", field, "name"))
        self.assertEqual(response.json()["field_versions"], written)
        self.assertEqual(resource.summary, "作者角色摘要")
        self.assertEqual(resource.name, "新名")

    def test_cleared_summary_during_generation_is_neither_replaced_nor_charged(self):
        route, resource, field, _ = self.targets[2]
        versions = field_versions(resource, ("prompt_details", field, "name", "summary"))

        def clear_summary(*args, **kwargs):
            Character.objects.filter(pk=resource.pk).update(summary="")
            return json.dumps({"summary": "新摘要" * 60, "supplement": "新設定"})

        with patch("books.services.complete_chat", side_effect=clear_summary):
            response = self.fill(route, resource, expected_versions=versions)
        self.assertEqual(response.status_code, 201)
        resource.refresh_from_db()
        self.assertEqual(resource.summary, "")
        self.assertNotIn("summary", response.json()["field_versions"])
        self.assertEqual(self.user.transactions.get().delta, -1)

    def test_timeout_recovery_while_waiting_prevents_late_write_or_second_refund(self):
        route, resource, field, _ = self.targets[0]
        before = getattr(resource, field)

        def recover_while_waiting(*args, **kwargs):
            hold = CreditReservation.objects.get()
            CreditReservation.objects.update(expires_at=timezone.now())
            self.assertEqual(recover_expired(), (1, hold.amount))
            return '{"supplement": "已退還的結果"}'

        with patch("books.services.complete_chat", side_effect=recover_while_waiting):
            response = self.fill(route, resource)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error"]["code"], "reservation_closed")
        self.assertEqual(response.json()["error"]["message"], site_text("gen.reservation_closed"))
        self.assertEqual(response.json()["error"]["balance"], 1000)
        self.assert_original(resource, field, before)
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 1000)
        self.assertFalse(self.user.transactions.exists())
        self.assertFalse(SettingChange.objects.exists())
        self.assertEqual(CreditReservation.objects.get().status, CreditReservation.Status.EXPIRED)

    def test_owner_change_while_waiting_refunds_without_exposing_new_settings(self):
        route, resource, _, _ = self.targets[1]
        new_owner = User.objects.create_user(birth_date="1990-01-01", username="new-owner")

        def transfer_book(*args, **kwargs):
            Book.objects.filter(pk=self.book.pk).update(owner=new_owner)
            Chapter.objects.filter(pk=resource.pk).update(prompt="新作者設定")
            return '{"supplement": "舊作者的模型結果"}'

        with patch("books.services.complete_chat", side_effect=transfer_book):
            response = self.fill(route, resource)
        self.assertEqual(response.status_code, 404)
        self.assertNotIn("current_values", response.content.decode())
        resource.refresh_from_db()
        self.assertEqual(resource.prompt, "新作者設定")
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 1000)
        self.assertFalse(self.user.transactions.exists())
        self.assertEqual(CreditReservation.objects.get().status, CreditReservation.Status.REFUNDED)

    def test_recorder_error_does_not_leave_an_open_reservation(self):
        route, resource, field, _ = self.targets[0]
        before = getattr(resource, field)
        with patch("books.application.prompt_fill.start_call", side_effect=RuntimeError("recorder")):
            with self.assertRaisesRegex(RuntimeError, "recorder"):
                self.fill(route, resource)
        self.assert_original(resource, field, before)
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 1000)
        self.assertFalse(CreditReservation.objects.exists())

    def test_insufficient_balance_never_calls_the_provider_or_changes_content(self):
        self.user.credits = 0
        self.user.save(update_fields=["credits"])
        with patch("books.services.complete_chat") as provider:
            for route, resource, field, _ in self.targets:
                with self.subTest(route=route):
                    before = getattr(resource, field)
                    response = self.fill(route, resource)
                    self.assertEqual(response.status_code, 402)
                    self.assertEqual(response.json()["error"]["code"], "insufficient_credits")
                    self.assert_original(resource, field, before)
        provider.assert_not_called()
        self.assertFalse(self.user.transactions.exists())
        self.assertFalse(AiCallLog.objects.exists())

    def test_another_author_cannot_spend_their_credits_on_these_resources(self):
        other = User.objects.create_user(birth_date="1990-01-01", username="different-author", credits=1000)
        self.client.force_login(other)
        with patch("books.services.complete_chat") as provider:
            for route, resource, _, _ in self.targets:
                with self.subTest(route=route):
                    self.assertEqual(self.fill(route, resource).status_code, 404)
        provider.assert_not_called()
        other.refresh_from_db()
        self.assertEqual(other.credits, 1000)
        self.assertFalse(other.transactions.exists())

    def test_missing_models_do_not_reserve_credits(self):
        LlmModel.objects.update(is_active=False)
        with patch("books.services.complete_chat") as provider:
            for route, resource, _, _ in self.targets:
                with self.subTest(route=route):
                    response = self.fill(route, resource)
                    self.assertEqual(response.status_code, 400)
                    self.assertEqual(response.json()["error"]["code"], "no_model")
        provider.assert_not_called()
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 1000)

    def test_invalid_or_empty_replies_refund_and_preserve_every_resource(self):
        for reply in (
            "不是 JSON", '{"fields": [], "supplement": ""}',
            '{"fields": [{"label": null, "value": null}], "supplement": null, '
            '"name": null, "title": null, "summary": null}',
        ):
            with self.provider_reply(reply):
                for route, resource, field, purpose in self.targets:
                    with self.subTest(route=route, reply=reply):
                        before = getattr(resource, field)
                        response = self.fill(route, resource)
                        self.assertEqual(response.status_code, 502)
                        self.assertEqual(response.json()["error"]["code"], "llm_error")
                        self.assert_original(resource, field, before)
                        self.user.refresh_from_db()
                        self.assertEqual(self.user.credits, 1000)
                        record = AiCallLog.objects.filter(purpose=purpose).latest("pk")
                        self.assertEqual(record.status, AiCallLog.Status.FAILED)
        self.assertFalse(self.user.transactions.exists())

    def test_unusable_naming_output_refunds_without_clearing_any_prompt(self):
        reply = json.dumps({"title": "AI 章名", "name": "AI 名稱", "summary": "AI 摘要"})
        with self.provider_reply(reply):
            for route, resource, field, purpose in self.targets:
                with self.subTest(route=route):
                    before, updated_at = getattr(resource, field), resource.updated_at
                    response = self.fill(route, resource)
                    self.assertEqual(response.status_code, 502)
                    self.assertEqual(response.json()["error"]["code"], "llm_error")
                    self.assert_original(resource, field, before)
                    self.assertEqual(resource.updated_at, updated_at)
                    self.user.refresh_from_db()
                    self.assertEqual(self.user.credits, 1000)
                    record = AiCallLog.objects.get(purpose=purpose)
                    self.assertEqual((record.status, record.charged_credits), (AiCallLog.Status.FAILED, 0))
        self.assertFalse(self.user.transactions.exists())

    def test_ignored_naming_output_does_not_increase_the_charge(self):
        reply = json.dumps({
            "fields": [{"label": "甲", "value": "乙"}], "supplement": "",
            "title": "章" * 100, "name": "名" * 100, "summary": "摘" * 100,
        })
        with self.provider_reply(reply):
            for index, (route, resource, _, purpose) in enumerate(self.targets, start=1):
                with self.subTest(route=route):
                    response = self.fill(route, resource)
                    self.assertEqual(response.status_code, 201)
                    self.assertEqual(response.json()["balance"], 1000 - index)
                    self.assertEqual(AiCallLog.objects.get(purpose=purpose).charged_credits, 1)

    def test_naming_completed_while_waiting_is_preserved_for_chapters_characters_and_props(self):
        reply = json.dumps({
            "fields": [{"label": "新欄位", "value": "新內容"}], "supplement": "新補充",
            "title": "AI 章名", "name": "AI 名稱", "summary": "AI 摘要",
        })
        for route, resource, field, _ in self.targets[1:]:
            with self.subTest(route=route):
                chapter = isinstance(resource, Chapter)
                name_field = "title" if chapter else "name"
                blank = site_text("book.untitled" if chapter else f"{resource._meta.model_name}.untitled")
                initial = {name_field: blank}
                newer = {name_field: "作者剛取的新名字"}
                if not chapter:
                    initial["summary"] = ""
                    newer["summary"] = "作者剛寫的新摘要"
                type(resource).objects.filter(pk=resource.pk).update(**initial)

                def complete(*args, **kwargs):
                    type(resource).objects.filter(pk=resource.pk).update(**newer)
                    return reply

                with patch("books.services.complete_chat", side_effect=complete):
                    response = self.fill(route, resource)
                self.assertEqual(response.status_code, 201)
                resource.refresh_from_db()
                self.assertEqual(getattr(resource, name_field), newer[name_field])
                self.assertEqual(response.json()[name_field], newer[name_field])
                if not chapter:
                    self.assertEqual(resource.summary, newer["summary"])
                    self.assertEqual(response.json()["summary"], newer["summary"])
                self.assertEqual(getattr(resource, field), "新補充")

    def test_naming_only_output_that_became_unusable_while_waiting_preserves_the_prompt(self):
        route, resource, field, purpose = self.targets[2]
        Character.objects.filter(pk=resource.pk).update(name=site_text("character.untitled"), summary="")

        def complete(*args, **kwargs):
            Character.objects.filter(pk=resource.pk).update(name="作者新名", summary="作者新摘要")
            return json.dumps({"name": "AI 名稱", "summary": "AI 摘要"})

        before = getattr(resource, field)
        with patch("books.services.complete_chat", side_effect=complete):
            response = self.fill(route, resource)
        self.assertEqual(response.status_code, 502)
        self.assert_original(resource, field, before)
        self.assertEqual((resource.name, resource.summary), ("作者新名", "作者新摘要"))
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 1000)
        self.assertFalse(self.user.transactions.exists())
        self.assertEqual(AiCallLog.objects.get(purpose=purpose).charged_credits, 0)

    def test_usable_naming_only_output_preserves_existing_prompt_and_bills_only_new_names(self):
        for index, (route, resource, field, purpose) in enumerate(self.targets[1:], start=1):
            with self.subTest(route=route):
                chapter = isinstance(resource, Chapter)
                name_field = "title" if chapter else "name"
                blank = site_text("book.untitled" if chapter else f"{resource._meta.model_name}.untitled")
                initial = {name_field: blank}
                if not chapter:
                    initial["summary"] = ""
                type(resource).objects.filter(pk=resource.pk).update(**initial)
                resource.prompt_details.update(value="作者長篇原稿" * 300)
                reply = {name_field: "新名"}
                if not chapter:
                    reply["summary"] = "新摘要"
                before = getattr(resource, field)
                with self.provider_reply(json.dumps(reply)):
                    response = self.fill(route, resource)
                self.assertEqual(response.status_code, 201)
                resource.refresh_from_db()
                self.assertEqual(getattr(resource, name_field), "新名")
                self.assertEqual(getattr(resource, field), before)
                self.assertEqual(response.json()["supplement"], before)
                self.assertEqual(response.json()["details"], [{"label": "作者欄位", "value": "作者長篇原稿" * 300}])
                self.assertEqual(resource.prompt_details.get().value, "作者長篇原稿" * 300)
                self.assertEqual(response.json()["balance"], 1000 - index)
                record = AiCallLog.objects.get(purpose=purpose)
                self.assertEqual(record.charged_credits, 1)
                self.assertEqual(record.response_meta["fields"], 0)

    def test_every_resource_caps_charges_and_records_its_own_purpose(self):
        reply = json.dumps({"fields": [{"label": "新欄位", "value": "內容"}], "supplement": "補充" * 3000})
        estimate = self.model.estimate_cost(SUGGEST_ESTIMATE_CHARS)
        with self.provider_reply(reply) as provider:
            for route, resource, field, purpose in self.targets:
                with self.subTest(route=route):
                    self.user.refresh_from_db()
                    before = self.user.credits
                    response = self.fill(route, resource)
                    self.assertEqual(response.status_code, 201)
                    body = response.json()
                    resource.refresh_from_db()
                    self.assertEqual(body["supplement"], getattr(resource, field))
                    self.assertEqual(body["balance"], before - estimate)
                    self.assertEqual(body["details"], [{"label": "新欄位", "value": "內容"}])
                    self.assertEqual(self.user.transactions.latest("pk").delta, -estimate)
                    record = AiCallLog.objects.get(purpose=purpose)
                    self.assertEqual(record.status, AiCallLog.Status.SUCCEEDED)
                    self.assertEqual(record.charged_credits, estimate)
                    self.assertEqual(record.target_id, str(resource.pk))
                    self.assertEqual(provider.call_args.kwargs["response_format"], {"type": "json_object"})

    def test_zero_rate_still_charges_the_minimum_and_preserves_author_names(self):
        self.user.credits = len(self.targets)
        self.user.save(update_fields=["credits"])
        self.model.rate_per_kchars = 0
        self.model.save(update_fields=["rate_per_kchars"])
        reply = json.dumps({
            "fields": [{"label": "新欄位", "value": "新內容"}], "supplement": "補充",
            "title": "AI 章名", "name": "AI 名稱", "summary": "AI 摘要",
        })
        with self.provider_reply(reply):
            for index, (route, resource, _, purpose) in enumerate(self.targets, start=1):
                with self.subTest(route=route):
                    response = self.fill(route, resource)
                    self.assertEqual(response.status_code, 201)
                    body = response.json()
                    self.assertEqual(body["balance"], len(self.targets) - index)
                    expected = {"details", "supplement", "balance", "note"}
                    if isinstance(resource, (Character, Prop)):
                        expected.update({"name", "summary"})
                        self.assertEqual(body["name"], resource.name)
                        self.assertEqual(body["summary"], resource.summary)
                    elif isinstance(resource, Chapter):
                        expected.add("title")
                        self.assertEqual(body["title"], resource.title)
                    self.assertEqual(set(body), expected)
                    self.assertEqual(AiCallLog.objects.get(purpose=purpose).charged_credits, 1)
        self.assertEqual(list(self.user.transactions.values_list("delta", flat=True)), [-1] * 4)

    def test_failed_resource_write_rolls_back_details_and_refunds_the_reservation(self):
        apply = PromptFillTarget.apply
        failure = RuntimeError("resource write failed")

        def write_then_fail(target, *args):
            apply(target, *args)
            raise failure

        reply = '{"fields": [{"label": "新欄位", "value": "新內容"}], "supplement": "新補充"}'
        with self.provider_reply(reply), patch.object(PromptFillTarget, "apply", write_then_fail):
            for route, resource, field, purpose in self.targets:
                with self.subTest(route=route):
                    before = getattr(resource, field)
                    with self.assertRaises(RuntimeError) as raised:
                        self.fill(route, resource)
                    self.assertIs(raised.exception, failure)
                    self.assert_original(resource, field, before)
                    self.user.refresh_from_db()
                    self.assertEqual(self.user.credits, 1000)
                    self.assertEqual(AiCallLog.objects.get(purpose=purpose).status, AiCallLog.Status.FAILED)
        self.assertFalse(self.user.transactions.exists())

    def test_failed_settlement_rolls_back_saved_content_and_does_not_double_refund(self):
        settle = User.settle_credits
        failure = DatabaseError("settlement failed")

        def settle_then_fail(user, reserved, actual_cost, *args):
            settle(user, reserved, actual_cost, *args)
            if actual_cost:
                raise failure

        reply = '{"fields": [{"label": "新欄位", "value": "新內容"}], "supplement": "新補充"}'
        with self.provider_reply(reply), patch.object(User, "settle_credits", settle_then_fail):
            for route, resource, field, purpose in self.targets:
                with self.subTest(route=route):
                    before = getattr(resource, field)
                    with self.assertRaises(DatabaseError) as raised:
                        self.fill(route, resource)
                    self.assertIs(raised.exception, failure)
                    self.assert_original(resource, field, before)
                    self.user.refresh_from_db()
                    self.assertEqual(self.user.credits, 1000)
                    self.assertEqual(AiCallLog.objects.get(purpose=purpose).status, AiCallLog.Status.FAILED)
        self.assertFalse(self.user.transactions.exists())
