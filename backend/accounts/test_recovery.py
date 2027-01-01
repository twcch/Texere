"""備援碼的單次消耗、密碼失效、資料隔離與原子回滾。"""
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import DatabaseError
from django.test import Client, TestCase
from django.urls import reverse

from .models import CreditTransaction, SupportPackPurchase, UserRecoveryCode
from .recovery import code_digest, recover_password, replace_codes


class RecoveryTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = get_user_model().objects.create_user(
            username="recovery-owner", password="Old-secret-752!", birth_date="1990-01-01",
            email="unverified@example.com", credits=57,
        )
        self.setup_url = reverse("accounts:recovery_setup")
        self.recover_url = reverse("accounts:recovery")

    def post_recovery(self, code, **kwargs):
        return self.client.post(self.recover_url, {
            "username": self.user.username, "recovery_code": code,
            "new_password1": "Changed-secret-672!", "new_password2": "Changed-secret-672!", **kwargs,
        })

    def test_setup_requires_login_current_password_and_csrf(self):
        self.assertEqual(self.client.get(self.setup_url).status_code, 302)
        self.client.force_login(self.user)
        response = self.client.post(self.setup_url, {"password": "wrong"})
        self.assertIsNone(response.context["codes"])
        self.assertEqual(UserRecoveryCode.objects.count(), 0)
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.user)
        self.assertEqual(csrf_client.post(self.setup_url, {"password": "Old-secret-752!"}).status_code, 403)

    def test_plain_codes_shown_once_and_cache_prevented(self):
        self.client.force_login(self.user)
        response = self.client.post(self.setup_url, {"password": "Old-secret-752!"})
        codes = response.context["codes"]
        self.assertEqual(len(set(codes)), 8)
        self.assertEqual(UserRecoveryCode.objects.count(), 8)
        self.assertIn("no-store", response["Cache-Control"])
        for row in UserRecoveryCode.objects.all():
            self.assertNotIn(row.digest, codes)
            self.assertNotEqual(row.password_fingerprint, self.user.password)
        again = self.client.get(self.setup_url)
        self.assertIsNone(again.context["codes"])
        for code in codes:
            self.assertNotContains(again, code)
        self.assertEqual(again.context["remaining"], 8)

    def test_success_changes_only_password_and_consumes_one_code(self):
        before = get_user_model().objects.values().get(pk=self.user.pk)
        codes = replace_codes(self.user, "Old-secret-752!")
        self.assertRedirects(self.post_recovery(codes[0].lower().replace("-", " ")), reverse("accounts:login"))
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("Changed-secret-672!"))
        after = get_user_model().objects.values().get(pk=self.user.pk)
        self.assertEqual({k: v for k, v in before.items() if k != "password"}, {k: v for k, v in after.items() if k != "password"})
        self.assertEqual(UserRecoveryCode.objects.filter(used_at__isnull=True).count(), 7)
        self.assertEqual((CreditTransaction.objects.count(), SupportPackPurchase.objects.count()), (0, 0))
        self.assertFalse(recover_password(self.user.username, codes[0], "Another-secret-326!"))
        self.assertTrue(recover_password(self.user.username, codes[1], "Another-secret-326!"))

    def test_reset_invalidates_existing_sessions_without_logging_in(self):
        codes = replace_codes(self.user, "Old-secret-752!")
        old = Client()
        old.force_login(self.user)
        self.post_recovery(codes[0])
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertEqual(old.get(reverse("accounts:account")).status_code, 302)
        self.assertFalse(self.client.login(username=self.user.username, password="Old-secret-752!"))
        self.assertTrue(self.client.login(username=self.user.username, password="Changed-secret-672!"))

    def test_rotation_and_regular_password_change_invalidate_previous_codes(self):
        old = replace_codes(self.user, "Old-secret-752!")
        new = replace_codes(self.user, "Old-secret-752!")
        self.assertFalse(recover_password(self.user.username, old[0], "Another-secret-326!"))
        self.user.set_password("Regular-change-923!")
        self.user.save(update_fields=["password"])
        self.assertFalse(recover_password(self.user.username, new[0], "Another-secret-326!"))

    def test_unsuccessful_recovery_never_renders_submitted_code(self):
        code = replace_codes(self.user, "Old-secret-752!")[0]
        response = self.post_recovery(code, new_password2="mismatch")
        self.assertNotContains(response, code)
        self.assertEqual(response.context["form"]["username"].value(), self.user.username)

    def test_code_replacement_rechecks_current_password_before_writing(self):
        old = replace_codes(self.user, "Old-secret-752!")
        get_user_model().objects.filter(pk=self.user.pk).update(is_active=False)
        self.assertIsNone(replace_codes(self.user, "Old-secret-752!"))
        self.assertTrue(UserRecoveryCode.objects.filter(digest=code_digest(old[0])).exists())

    def test_rotating_codes_during_password_hashing_invalidates_the_old_request(self):
        code = replace_codes(self.user, "Old-secret-752!")[0]

        def rotate(password):
            from django.contrib.auth.hashers import make_password

            replace_codes(self.user, "Old-secret-752!")
            return make_password(password)

        with patch("accounts.recovery.make_password", side_effect=rotate):
            self.assertFalse(recover_password(self.user.username, code, "Another-secret-326!"))
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("Old-secret-752!"))
        self.assertEqual(UserRecoveryCode.objects.filter(used_at__isnull=True).count(), 8)

    def test_missing_duplicate_email_inactive_and_wrong_code_do_not_bypass_proof(self):
        codes = replace_codes(self.user, "Old-secret-752!")
        get_user_model().objects.create_user(username="duplicate-mail", email=self.user.email)
        cases = [dict(username="missing"), dict(recovery_code="WRONG"), dict(username="duplicate-mail")]
        for overrides in cases:
            response = self.post_recovery(codes[0], **overrides)
            self.assertContains(response, "無法重設密碼")
        self.user.is_active = False
        self.user.save(update_fields=["is_active"])
        self.assertFalse(recover_password(self.user.username, codes[0], "Another-secret-326!"))
        self.assertEqual(UserRecoveryCode.objects.filter(used_at__isnull=True).count(), 8)

    def test_password_strength_mismatch_and_throttle_preserve_codes(self):
        codes = replace_codes(self.user, "Old-secret-752!")
        self.post_recovery(codes[0], new_password1="123", new_password2="123")
        self.post_recovery(codes[0], new_password2="mismatch")
        with patch("accounts.recovery_views.is_blocked", return_value=True):
            self.assertContains(self.post_recovery(codes[0]), "無法重設密碼")
        self.assertEqual(UserRecoveryCode.objects.filter(used_at__isnull=True).count(), 8)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("Old-secret-752!"))

    def test_database_failure_rolls_back_code_consumption(self):
        codes = replace_codes(self.user, "Old-secret-752!")
        with patch("accounts.recovery.make_password", side_effect=DatabaseError("test failure")):
            with self.assertRaises(DatabaseError):
                recover_password(self.user.username, codes[0], "Another-secret-326!")
        self.assertTrue(UserRecoveryCode.objects.filter(digest=code_digest(codes[0]), used_at__isnull=True).exists())
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("Old-secret-752!"))

    def test_recovery_requires_csrf_and_old_member_can_setup_without_birth_date(self):
        client = Client(enforce_csrf_checks=True)
        self.assertEqual(client.post(self.recover_url, {}).status_code, 403)
        self.user.birth_date = None
        self.user.save(update_fields=["birth_date"])
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(self.setup_url).status_code, 200)

    def test_concurrent_password_change_does_not_consume_code_or_overwrite_newer_hash(self):
        codes = replace_codes(self.user, "Old-secret-752!")
        real_filter = get_user_model().objects.filter

        def competing_change(**kwargs):
            query = real_filter(**kwargs)
            if "password" in kwargs:
                query.update = lambda **fields: 0
            return query

        with patch("accounts.recovery.User.objects.filter", side_effect=competing_change):
            self.assertFalse(recover_password(self.user.username, codes[0], "Another-secret-326!"))
        self.assertEqual(UserRecoveryCode.objects.filter(used_at__isnull=True).count(), 8)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("Old-secret-752!"))

    def test_replacement_failure_keeps_original_codes(self):
        codes = replace_codes(self.user, "Old-secret-752!")
        with patch("accounts.recovery.UserRecoveryCode.objects.bulk_create", side_effect=DatabaseError("test failure")):
            with self.assertRaises(DatabaseError):
                replace_codes(self.user, "Old-secret-752!")
        self.assertTrue(recover_password(self.user.username, codes[0], "Another-secret-326!"))

    def test_transient_database_errors_keep_bound_forms_and_offer_retry(self):
        codes = replace_codes(self.user, "Old-secret-752!")
        with patch("accounts.recovery_views.recover_password", side_effect=DatabaseError("busy")):
            response = self.post_recovery(codes[0])
            self.assertContains(response, "無法重設密碼")
            self.assertEqual(response.context["form"].data["username"], self.user.username)
        self.client.force_login(self.user)
        with patch("accounts.recovery_views.replace_codes", side_effect=DatabaseError("busy")):
            response = self.client.post(self.setup_url, {"password": "Old-secret-752!"})
            self.assertContains(response, "無法重設密碼")
        self.assertEqual(UserRecoveryCode.objects.filter(used_at__isnull=True).count(), 8)

    def test_valid_code_still_checks_password_against_actual_private_profile(self):
        self.user.email = "distinct-private-address@example.com"
        self.user.save(update_fields=["email"])
        codes = replace_codes(self.user, "Old-secret-752!")
        response = self.post_recovery(codes[0], new_password1="distinct-private-address", new_password2="distinct-private-address")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["form"].errors)
        self.assertEqual(UserRecoveryCode.objects.filter(used_at__isnull=True).count(), 8)
