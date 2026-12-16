"""生日必填、補填與足歲邊界；未知生日不能被當作成年。"""

from datetime import date, datetime
from importlib import import_module
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.apps import apps
from django.contrib import admin
from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import RequestFactory, SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from core.models import SiteText

from .forms import BirthDateForm, ProfileForm, RegisterForm
from .models import User


class UserAgeTests(SimpleTestCase):
    def test_twentieth_birthday_unlocks_on_the_day(self):
        user = User(birth_date=date(2006, 9, 30))
        self.assertFalse(user.is_at_least(20, date(2026, 9, 29)))
        self.assertTrue(user.is_at_least(20, date(2026, 9, 30)))
        self.assertTrue(user.is_at_least(20, date(2026, 10, 1)))

    def test_missing_invalid_and_future_birthdays_do_not_grant_access(self):
        for birthday in (None, "", "not-a-date", date(2027, 1, 1)):
            with self.subTest(birthday=birthday):
                self.assertFalse(User(birth_date=birthday).is_at_least(20, date(2026, 9, 30)))

    def test_orm_date_string_works_before_refresh(self):
        self.assertTrue(User(birth_date="1990-01-01").is_at_least(20, date(2026, 9, 30)))

    def test_february_29_is_not_rounded_up_on_february_28(self):
        user = User(birth_date=date(2004, 2, 29))
        self.assertFalse(user.is_at_least(20, date(2024, 2, 28)))
        self.assertTrue(user.is_at_least(20, date(2024, 2, 29)))
        self.assertFalse(user.is_at_least(21, date(2025, 2, 28)))
        self.assertTrue(user.is_at_least(21, date(2025, 3, 1)))

    def test_default_date_uses_site_timezone_not_utc_day(self):
        user = User(birth_date=date(2006, 9, 30))
        utc_evening = datetime(2026, 9, 29, 16, 0, tzinfo=ZoneInfo("UTC"))
        with timezone.override("Asia/Taipei"), patch("django.utils.timezone.now", return_value=utc_evening):
            self.assertTrue(user.is_at_least(20))


class BirthDateFormTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def registration(self, **overrides):
        payload = {
            "username": "birthday-reader", "email": "birthday@example.com",
            "password1": "River-Train-Passphrase-2026!", "password2": "River-Train-Passphrase-2026!",
            "birth_date": "2006-09-30",
        }
        payload.update(overrides)
        return payload

    def test_registration_requires_birth_date_and_does_not_create_an_account(self):
        payload = self.registration()
        del payload["birth_date"]
        response = self.client.post(reverse("accounts:register"), payload)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["form"].errors.as_data()["birth_date"][0].code, "required")
        self.assertFalse(User.objects.filter(username=payload["username"]).exists())

    def test_registration_saves_calendar_date_and_allows_members_under_twenty(self):
        response = self.client.post(reverse("accounts:register"), self.registration(birth_date="2010-02-28"))
        self.assertEqual(response.status_code, 302)
        user = User.objects.get(username="birthday-reader")
        self.assertEqual(user.birth_date, date(2010, 2, 28))

    def test_registration_rejects_invalid_and_future_dates(self):
        for birthday, code in (("2006-02-30", "invalid"), ("9999-01-01", "birth_date_future")):
            with self.subTest(birthday=birthday):
                form = RegisterForm(self.registration(birth_date=birthday))
                self.assertFalse(form.is_valid())
                self.assertEqual(form.errors.as_data()["birth_date"][0].code, code)

    def test_birth_date_errors_use_current_editable_copy(self):
        for key, text, birthday in (
            ("auth.birth_date_invalid", "請檢查年月日", "bad-date"),
            ("auth.birth_date_future", "請勿填未來日期", "9999-01-01"),
        ):
            with self.subTest(key=key):
                SiteText.objects.update_or_create(key=key, defaults={"text": text})
                form = RegisterForm(self.registration(birth_date=birthday))
                self.assertEqual(form.errors["birth_date"], [text])

    def test_unknown_birth_date_can_be_filled_once_in_profile(self):
        user = User.objects.create_user("legacy", email="legacy@example.com")
        form = ProfileForm({"email": user.email, "pen_name": "", "birth_date": "1990-01-01"}, instance=user)
        self.assertFalse(form.fields["birth_date"].disabled)
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        user.refresh_from_db()
        self.assertEqual(user.birth_date, date(1990, 1, 1))

    def test_profile_rejects_tampering_with_a_known_birth_date(self):
        user = User.objects.create_user("teen", email="teen@example.com", birth_date=date(2010, 2, 28))
        form = ProfileForm({"email": user.email, "pen_name": "新筆名", "birth_date": "1990-01-01"}, instance=user)
        self.assertTrue(form.fields["birth_date"].disabled)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertNotIn("birth_date", form.changed_data)
        form.save()
        user.refresh_from_db()
        self.assertEqual(user.birth_date, date(2010, 2, 28))
        self.assertEqual(user.pen_name, "新筆名")

    def test_completion_form_requires_a_valid_date_and_locks_known_date(self):
        unknown = User(username="legacy")
        for birthday, code in (("", "required"), ("2001-02-29", "invalid"), ("9999-01-01", "birth_date_future")):
            with self.subTest(birthday=birthday):
                form = BirthDateForm({"birth_date": birthday}, instance=unknown)
                self.assertFalse(form.is_valid())
                self.assertEqual(form.errors.as_data()["birth_date"][0].code, code)
        known = User(username="teen", birth_date=date(2010, 2, 28))
        form = BirthDateForm({"birth_date": "1990-01-01"}, instance=known)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["birth_date"], known.birth_date)

    def test_admin_creation_requires_birth_date_and_rejects_future_date(self):
        request = RequestFactory().get("/admin/accounts/user/add/")
        request.user = User(is_superuser=True, is_staff=True)
        form_class = admin.site._registry[User].get_form(request)
        for birthday, code in (("", "required"), ("9999-01-01", "birth_date_future")):
            with self.subTest(birthday=birthday):
                form = form_class(self.registration(birth_date=birthday))
                self.assertFalse(form.is_valid())
                self.assertEqual(form.errors.as_data()["birth_date"][0].code, code)
        form = form_class(self.registration())
        self.assertTrue(form.is_valid(), form.errors)

    def test_admin_can_correct_an_existing_birth_date(self):
        user = User.objects.create_user("correction", birth_date=date(2010, 2, 28))
        request = RequestFactory().get(f"/admin/accounts/user/{user.pk}/change/")
        request.user = User(is_superuser=True, is_staff=True)
        form_class = admin.site._registry[User].get_form(
            request, obj=user, fields=("username", "birth_date"),
        )
        form = form_class({"username": user.username, "birth_date": "1990-01-01"}, instance=user)
        self.assertFalse(form.fields["birth_date"].disabled)
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        user.refresh_from_db()
        self.assertEqual(user.birth_date, date(1990, 1, 1))


class BirthDateCommandTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def create_admin(self, **kwargs):
        call_command(
            "createsuperuser", username="command-admin", email="command@example.com",
            interactive=False, stdout=StringIO(), **kwargs,
        )

    def test_noninteractive_superuser_requires_birth_date(self):
        with patch.dict("os.environ", {}, clear=True), self.assertRaisesMessage(CommandError, "--birth_date"):
            self.create_admin()
        self.assertFalse(User.objects.filter(username="command-admin").exists())

    def test_noninteractive_superuser_validates_date(self):
        for birthday in ("not-a-date", "9999-01-01"):
            with self.subTest(birthday=birthday), self.assertRaises(CommandError):
                self.create_admin(birth_date=birthday)
        self.assertFalse(User.objects.filter(username="command-admin").exists())

    def test_noninteractive_superuser_saves_birth_date(self):
        self.create_admin(birth_date="1993-12-18")
        self.assertEqual(User.objects.get(username="command-admin").birth_date, date(1993, 12, 18))


class BirthDateBackfillTests(TestCase):
    def backfill(self):
        migration = import_module("accounts.migrations.0011_user_birth_date")
        migration.backfill_admin_birth_date(apps, SimpleNamespace(connection=connection))

    def test_only_exact_admin_username_with_missing_birth_date_is_backfilled(self):
        administrator = User.objects.create_user("admin")
        other = User.objects.create_superuser("operator")
        similar = User.objects.create_user("Admin")
        self.backfill()
        for user in (administrator, other, similar):
            user.refresh_from_db()
        self.assertEqual(administrator.birth_date, date(1993, 12, 18))
        self.assertIsNone(other.birth_date)
        self.assertIsNone(similar.birth_date)

    def test_existing_admin_birth_date_is_preserved(self):
        administrator = User.objects.create_user("admin", birth_date=date(1980, 1, 2))
        self.backfill()
        administrator.refresh_from_db()
        self.assertEqual(administrator.birth_date, date(1980, 1, 2))
