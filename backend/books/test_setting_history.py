"""AI 設定快照與費用同交易；撤回有衝突保護且不改帳本／正文。"""
import json
from unittest.mock import patch

from django.core.cache import cache
from django.db import DatabaseError
from django.test import Client, TestCase
from django.urls import reverse

from accounts.models import User
from accounts.reservations import reserve
from core.models import SiteConfiguration

from .application.fill_targets import (
    BookPromptFill,
    ChapterPromptFill,
    CharacterPromptFill,
    PropPromptFill,
)
from .experience_models import SettingChange
from .models import Book, Chapter, Character, Genre, LlmModel, Prop
from .setting_history import (
    SettingConflict,
    capture,
    fingerprint,
    record_change,
    record_note_change,
    undo_change,
)
from .utils import replace_prompt_details


class SettingHistoryTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user(username="settings-author", birth_date="1990-01-01", credits=1000)
        self.model = LlmModel.objects.create(name="測試模型", vendor="test", openrouter_id="test/model", rate_per_kchars=10)
        self.book = Book.objects.create(owner=self.user, title="作者書", default_model=self.model, global_prompt="作者原設定")
        self.chapter = Chapter.objects.create(book=self.book, order=1, title="作者章名", content="PROTECTED_BODY", prompt="原章設定", status="done")
        self.character = Character.objects.create(book=self.book, name="角色", profile="原角色設定", ai_notes="保留註記")
        self.prop = Prop.objects.create(book=self.book, name="物件", profile="原物件設定")
        self.client.force_login(self.user)
        SiteConfiguration.get()

    def change_for(self, target):
        before = capture(target.resource, target.target_type)
        setattr(target.resource, target.supplement_field, "AI 新設定 <script>unsafe</script>")
        target.resource.save(update_fields=[target.supplement_field])
        return record_change(target, before, 3)

    def test_every_fill_target_has_preview_undo_and_preserves_unrelated_data_and_money(self):
        for target in [BookPromptFill(self.book), ChapterPromptFill(self.chapter), CharacterPromptFill(self.character), PropPromptFill(self.prop)]:
            replace_prompt_details(target.resource.prompt_details, [{"label": "原欄位", "value": "逐字保留\n空白  "}])
            change = self.change_for(target)
            page = self.client.get(reverse("books:setting_history", args=[self.book.pk]), {"change": change.pk})
            self.assertContains(page, "&lt;script&gt;unsafe&lt;/script&gt;")
            self.assertTrue(page.context["preview"]["can_undo"])
            response = self.client.post(reverse("books:setting_undo", args=[self.book.pk, change.pk]), {"expected_version": page.context["preview"]["token"]})
            self.assertEqual(response.status_code, 302)
            target.resource.refresh_from_db()
            self.assertEqual(capture(target.resource, target.target_type), change.before)
            change.refresh_from_db()
            self.assertIsNotNone(change.undone_at)
        self.chapter.refresh_from_db()
        self.character.refresh_from_db()
        self.user.refresh_from_db()
        self.assertEqual(self.chapter.content, "PROTECTED_BODY")
        self.assertEqual(self.character.ai_notes, "保留註記")
        self.assertEqual((self.user.credits, self.user.transactions.count()), (1000, 0))

    def test_later_edit_generation_deletion_and_replay_do_not_overwrite_author(self):
        change = self.change_for(BookPromptFill(self.book))
        token = fingerprint(change.after)
        self.book.global_prompt = "後續作者輸入"
        self.book.save(update_fields=["global_prompt"])
        with self.assertRaises(SettingConflict):
            undo_change(change.pk, self.user, token)
        self.book.refresh_from_db()
        self.assertEqual(self.book.global_prompt, "後續作者輸入")
        chapter_change = self.change_for(ChapterPromptFill(self.chapter))
        Chapter.objects.filter(pk=self.chapter.pk).update(status="generating")
        with self.assertRaises(SettingConflict):
            undo_change(chapter_change.pk, self.user, fingerprint(chapter_change.after))
        prop_change = self.change_for(PropPromptFill(self.prop))
        self.prop.delete()
        with self.assertRaises(SettingConflict):
            undo_change(prop_change.pk, self.user, fingerprint(prop_change.after))

    def test_undo_failure_rolls_back_settings_and_snapshot_state(self):
        change = self.change_for(BookPromptFill(self.book))
        with patch("books.setting_history.replace_prompt_details", side_effect=DatabaseError("failed")):
            with self.assertRaises(DatabaseError):
                undo_change(change.pk, self.user, fingerprint(change.after))
        self.book.refresh_from_db()
        change.refresh_from_db()
        self.assertEqual(capture(self.book, "book"), change.after)
        self.assertIsNone(change.undone_at)

    def test_paid_fill_snapshot_failure_refunds_and_keeps_original_settings(self):
        before = capture(self.book, "book")
        raw = json.dumps({"fields": [{"label": "AI 欄位", "value": "AI 內容"}], "supplement": "AI 補充"})
        with patch("books.services.complete_chat", return_value=raw), patch("books.application.prompt_fill.record_change", side_effect=DatabaseError("storage failure")):
            with self.assertRaises(DatabaseError):
                self.client.post(reverse("api:book_prompt_suggestions", args=[self.book.pk]), {}, content_type="application/json")
        self.book.refresh_from_db()
        self.user.refresh_from_db()
        self.assertEqual(capture(self.book, "book"), before)
        self.assertEqual(self.user.credits, 1000)
        self.assertFalse(SettingChange.objects.exists())
        self.assertFalse(self.user.transactions.exists())

    def test_history_requires_owner_age_and_csrf_and_does_not_leak_body(self):
        change = self.change_for(BookPromptFill(self.book))
        url = reverse("books:setting_history", args=[self.book.pk])
        self.assertNotContains(self.client.get(url), "PROTECTED_BODY")
        other = User.objects.create_user(username="other-settings", birth_date="1990-01-01")
        self.client.force_login(other)
        self.assertEqual(self.client.get(url).status_code, 404)
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.user)
        self.assertEqual(csrf.post(reverse("books:setting_undo", args=[self.book.pk, change.pk]), {}).status_code, 403)
        self.book.genre = Genre.objects.create(name="限制級設定", is_age_restricted=True)
        self.book.save(update_fields=["genre"])
        User.objects.filter(pk=self.user.pk).update(birth_date="2010-01-01")
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_retention_is_per_resource_and_does_not_remove_current_settings(self):
        for _ in range(22):
            self.change_for(BookPromptFill(self.book))
        self.assertEqual(SettingChange.objects.filter(scope="book").count(), 20)
        self.assertEqual(self.book.global_prompt, "AI 新設定 <script>unsafe</script>")

    def test_character_notes_batch_undo_is_atomic_and_leaves_profile_and_body_untouched(self):
        before = [{"id": self.character.pk, "name": self.character.name, "ai_notes": self.character.ai_notes}]
        after = [{**before[0], "ai_notes": "AI 新註記"}]
        Character.objects.filter(pk=self.character.pk).update(ai_notes="AI 新註記")
        change = record_note_change(self.book, self.chapter.pk, before, after, 2)
        undo_change(change.pk, self.user, fingerprint(change.after))
        self.character.refresh_from_db()
        self.chapter.refresh_from_db()
        self.assertEqual(self.character.ai_notes, "保留註記")
        self.assertEqual(self.character.profile, "原角色設定")
        self.assertEqual(self.chapter.content, "PROTECTED_BODY")
        with self.assertRaises(SettingConflict):
            undo_change(change.pk, self.user, fingerprint(change.before))

    def test_successful_notes_batch_snapshot_uses_actual_charge_and_undo_does_not_refund(self):
        from .application.character_notes import update_character_ai_notes
        hold = reserve(self.user, 10, "notes", target_id=self.chapter.pk)
        raw = json.dumps({"updates": [{"character_id": self.character.pk, "note": "收到新線索"}]})
        with patch("books.services.complete_chat", return_value=raw):
            updates, _, cost = update_character_ai_notes(None, self.user, self.book, self.chapter, self.model, SiteConfiguration.get(), [self.character], hold=hold)
        self.assertTrue(updates)
        change = SettingChange.objects.get(scope="notes")
        self.assertEqual(change.charged_credits, cost)
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 1000 - cost)
        ledger = list(self.user.transactions.values_list("pk", "delta"))
        undo_change(change.pk, self.user, fingerprint(change.after))
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 1000 - cost)
        self.assertEqual(list(self.user.transactions.values_list("pk", "delta")), ledger)

    def test_notes_snapshot_failure_refunds_only_notes_and_retains_completed_body(self):
        from .application.character_notes import update_character_ai_notes
        hold = reserve(self.user, 10, "notes", target_id=self.chapter.pk)
        raw = json.dumps({"updates": [{"character_id": self.character.pk, "note": "收到新線索"}]})
        with patch("books.services.complete_chat", return_value=raw), patch("books.application.character_notes.record_note_change", side_effect=DatabaseError("snapshot failed")):
            updates, warning, cost = update_character_ai_notes(None, self.user, self.book, self.chapter, self.model, SiteConfiguration.get(), [self.character], hold=hold)
        self.assertEqual((updates, cost), ([], 0))
        self.assertTrue(warning)
        self.user.refresh_from_db()
        self.character.refresh_from_db()
        self.chapter.refresh_from_db()
        self.assertEqual(self.user.credits, 1000)
        self.assertEqual(self.character.ai_notes, "保留註記")
        self.assertEqual(self.chapter.content, "PROTECTED_BODY")
        self.assertFalse(SettingChange.objects.exists())
