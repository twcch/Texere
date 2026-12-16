"""密碼變更只保存密碼，保留同時發生的帳務與會員資料異動。"""
from unittest.mock import patch

from django.contrib import admin
from django.test import TestCase
from django.urls import reverse

from .forms import InkPasswordChangeForm
from .models import SupportPack, User
from .services import PurchaseTerms, purchase_support_pack


class PasswordChangeIntegrityTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            "password-member", password="Original-Password-2026!",
            birth_date="1990-01-01", credits=100,
        )
        self.pack = SupportPack.objects.create(name="付款入帳禮包", credits=50, price_twd=120)
        self.password_data = {
            "old_password": "Original-Password-2026!",
            "new_password1": "Replacement-Password-2026!",
            "new_password2": "Replacement-Password-2026!",
        }

    def change_wallet(self):
        """另一個請求已完成 credit 禮包付款入帳與 AI 預扣，並更正會員資料。"""
        other = User.objects.get(pk=self.user.pk)
        purchase_support_pack(user=other, support_pack=self.pack, terms=PurchaseTerms(
            name=self.pack.name, credits=50, price_twd=120, action="測試付款入帳",
        ))
        self.assertTrue(other.reserve_credits(30))
        User.objects.filter(pk=other.pk).update(pen_name="更新後署名")

    def test_saving_a_password_keeps_concurrent_wallet_and_profile_changes(self):
        form = InkPasswordChangeForm(user=self.user, data=self.password_data)
        self.assertTrue(form.is_valid(), form.errors)
        self.change_wallet()

        form.save()

        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 120)
        self.assertEqual(self.user.pen_name, "更新後署名")
        self.assertEqual(self.user.support_pack_purchases.get().balance_after, 150)
        self.assertEqual(self.user.transactions.get().delta, 50)
        self.assertTrue(self.user.check_password(self.password_data["new_password1"]))

    def test_commit_false_does_not_persist_a_password(self):
        form = InkPasswordChangeForm(user=self.user, data=self.password_data)
        self.assertTrue(form.is_valid(), form.errors)

        changed = form.save(commit=False)

        self.assertTrue(changed.check_password(self.password_data["new_password1"]))
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(self.password_data["old_password"]))

    def test_account_password_change_keeps_wallet_and_authenticated_session(self):
        self.client.force_login(self.user)
        original_save = InkPasswordChangeForm.save

        def save_after_other_request(form, commit=True):
            self.change_wallet()
            return original_save(form, commit=commit)

        with patch.object(InkPasswordChangeForm, "save", save_after_other_request):
            response = self.client.post(
                reverse("accounts:account"), {"form_type": "password", **self.password_data},
            )

        self.assertRedirects(response, reverse("accounts:account"))
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 120)
        self.assertTrue(self.user.check_password(self.password_data["new_password1"]))
        self.assertEqual(int(self.client.session["_auth_user_id"]), self.user.pk)

    def test_admin_password_route_keeps_concurrent_wallet_changes(self):
        staff = User.objects.create_superuser("password-admin", birth_date="1990-01-01")
        self.client.force_login(staff)
        form_class = admin.site._registry[User].change_password_form
        original_save = form_class.save

        def save_after_other_request(form, commit=True):
            self.change_wallet()
            return original_save(form, commit=commit)

        with patch.object(form_class, "save", save_after_other_request):
            response = self.client.post(
                reverse("admin:auth_user_password_change", args=[self.user.pk]),
                {
                    "password1": self.password_data["new_password1"],
                    "password2": self.password_data["new_password2"],
                    "usable_password": "true",
                },
            )

        self.assertRedirects(response, reverse("admin:accounts_user_change", args=[self.user.pk]))
        self.user.refresh_from_db()
        self.assertEqual(self.user.credits, 120)
        self.assertEqual(self.user.pen_name, "更新後署名")
        self.assertTrue(self.user.check_password(self.password_data["new_password1"]))

    def test_admin_disabling_a_password_keeps_concurrent_wallet_changes(self):
        form_class = admin.site._registry[User].change_password_form
        form = form_class(self.user, data={"usable_password": "false"})
        self.assertTrue(form.is_valid(), form.errors)
        self.change_wallet()

        form.save()

        self.user.refresh_from_db()
        self.assertFalse(self.user.has_usable_password())
        self.assertEqual(self.user.credits, 120)

    def test_admin_commit_false_keeps_enabled_and_disabled_passwords_unsaved(self):
        form_class = admin.site._registry[User].change_password_form
        for usable in ("true", "false"):
            with self.subTest(usable=usable):
                form = form_class(User.objects.get(pk=self.user.pk), data={
                    "password1": self.password_data["new_password1"],
                    "password2": self.password_data["new_password2"],
                    "usable_password": usable,
                })
                self.assertTrue(form.is_valid(), form.errors)

                changed = form.save(commit=False)

                self.assertEqual(changed.has_usable_password(), usable == "true")
                self.user.refresh_from_db()
                self.assertTrue(self.user.check_password(self.password_data["old_password"]))
