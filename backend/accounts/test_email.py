"""郵件管道：信箱驗證、重寄節流、改信箱重置、安全通知；未設定郵件主機時一律安靜略過。"""
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.models import SiteConfiguration

from .emailing import (
    email_enabled,
    send_security_notice,
    send_verification_email,
    verify_email_token,
)
from .forms import ProfileForm

User = get_user_model()


@override_settings(EMAIL_ENABLED=True, DEFAULT_FROM_EMAIL="noreply@example.com")
class EmailVerificationTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user(
            username="verify-me", email="me@example.com", password="Pw-2026-Mail!", birth_date="1990-01-01",
        )
        self.client.force_login(self.user)

    def test_verification_link_marks_the_matching_address_verified(self):
        token = send_verification_email(self.user, base_url="https://texere.example")
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["me@example.com"])
        self.assertIn("https://texere.example" + reverse("accounts:verify_email", args=[token]), mail.outbox[0].body)
        self.client.logout()
        response = self.client.get(reverse("accounts:verify_email", args=[token]))
        self.assertEqual(response.status_code, 302)
        self.user.refresh_from_db()
        self.assertIsNotNone(self.user.email_verified_at)

    def test_token_for_an_old_address_or_tampered_value_is_rejected(self):
        token = send_verification_email(self.user, base_url="https://texere.example")
        User.objects.filter(pk=self.user.pk).update(email="new@example.com")
        self.assertIsNone(verify_email_token(token))
        self.assertIsNone(verify_email_token(token + "x"))
        response = self.client.get(reverse("accounts:verify_email", args=[token]))
        self.assertEqual(response.status_code, 302)
        self.user.refresh_from_db()
        self.assertIsNone(self.user.email_verified_at)

    def test_resend_is_throttled_and_account_page_shows_status(self):
        url = reverse("accounts:send_verification")
        self.assertEqual(self.client.post(url).status_code, 302)
        self.assertEqual(len(mail.outbox), 1)
        self.client.post(url)
        self.assertEqual(len(mail.outbox), 1)
        page = self.client.get(reverse("accounts:account"))
        self.assertContains(page, url)

    def test_changing_the_email_resets_verification(self):
        User.objects.filter(pk=self.user.pk).update(email_verified_at=timezone.now())
        response = self.client.post(reverse("accounts:account"), {
            "form_type": "profile", "email": "changed@example.com", "pen_name": "", "birth_date": "1990-01-01",
        })
        self.assertEqual(response.status_code, 302)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "changed@example.com")
        self.assertIsNone(self.user.email_verified_at)

    def test_email_claimed_after_profile_validation_cannot_be_used(self):
        original_validate = ProfileForm.is_valid

        def validate_before_other_registration(form):
            valid = original_validate(form)
            User.objects.create_user("first-member", email="changed@example.com", birth_date="1990-01-01")
            return valid

        with patch.object(ProfileForm, "is_valid", validate_before_other_registration):
            response = self.client.post(reverse("accounts:account"), {
                "form_type": "profile", "email": "changed@example.com", "pen_name": "",
            })
        self.assertIn("email", response.context["profile_form"].errors)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "me@example.com")

    def test_password_change_sends_a_security_notice(self):
        response = self.client.post(reverse("accounts:account"), {
            "form_type": "password", "old_password": "Pw-2026-Mail!",
            "new_password1": "Pw-2026-Mail-New!", "new_password2": "Pw-2026-Mail-New!",
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("密碼", mail.outbox[0].subject)

    def test_registration_sends_verification_when_enabled(self):
        self.client.logout()
        SiteConfiguration.get()
        response = self.client.post(reverse("accounts:register"), {
            "username": "newbie", "email": "newbie@example.com", "pen_name": "", "birth_date": "1990-01-01",
            "password1": "Pw-2026-Newbie!", "password2": "Pw-2026-Newbie!",
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual([message.to for message in mail.outbox], [["newbie@example.com"]])


@override_settings(EMAIL_ENABLED=False)
class EmailDisabledTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user(username="no-mail", email="x@example.com", birth_date="1990-01-01")

    def test_nothing_is_sent_and_pages_do_not_offer_verification(self):
        self.assertFalse(email_enabled())
        self.assertIsNone(send_verification_email(self.user, base_url="https://texere.example"))
        send_security_notice(self.user, "password_changed")
        self.assertEqual(mail.outbox, [])
        self.client.force_login(self.user)
        page = self.client.get(reverse("accounts:account"))
        self.assertNotContains(page, reverse("accounts:send_verification"))
