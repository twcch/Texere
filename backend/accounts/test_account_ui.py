"""會員中心的焦點起點：總覽可見，驗證錯誤才由前端引導到摘要。"""
from html.parser import HTMLParser

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from .forms import InkAuthenticationForm, RegisterForm
from .models import User


class _AutofocusInputs(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "input" and "autofocus" in attributes:
            self.ids.append(attributes.get("id"))


class AccountFocusTests(TestCase):
    def test_account_has_no_forced_password_focus_and_auth_forms_keep_their_focus(self):
        cache.clear()
        self.addCleanup(cache.clear)
        user = User.objects.create_user("account-focus", birth_date="1990-01-01")
        self.client.force_login(user)

        response = self.client.get(reverse("accounts:account"))

        self.assertEqual(response.status_code, 200)
        parsed = _AutofocusInputs()
        parsed.feed(response.content.decode())
        self.assertEqual(parsed.ids, [])
        self.assertTrue(InkAuthenticationForm().fields["username"].widget.attrs["autofocus"])
        self.assertTrue(RegisterForm().fields["username"].widget.attrs["autofocus"])


class AccountFormRecoveryTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_failed_profile_save_keeps_the_saved_pen_name_in_the_header(self):
        user = User.objects.create_user("profile-keeper", birth_date="1990-01-01", pen_name="已存筆名",
                                        email="keeper@example.com")
        self.client.force_login(user)
        response = self.client.post(reverse("accounts:account"), {
            "form_type": "profile", "email": "不是信箱", "pen_name": "未儲存筆名", "birth_date": "1990-01-01",
        })
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn('<span class="nav-menu-name">已存筆名</span>', html)
        self.assertIn(">已存筆名</h2>", html)
        self.assertEqual(response.context["profile_form"]["pen_name"].value(), "未儲存筆名")
        user.refresh_from_db()
        self.assertEqual((user.pen_name, user.email), ("已存筆名", "keeper@example.com"))
