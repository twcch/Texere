"""登入、後台登入、註冊與邀請碼的暴力嘗試節流。

鎖的主要是「帳號＋來源網段」；單一帳號或單一網段要累積到高得多的次數才會被鎖，
私有／回環來源不做網段節流；被擋下時不洩漏密碼對錯，成功後歸零。
"""
import re
from unittest.mock import patch

from django.conf import settings
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from core.models import SiteConfiguration
from core.texts import site_text

from .forms import RegisterForm
from .models import InviteCode, User
from .throttle import LIMITS, is_blocked, record_failure, request_network

PASSWORD = "correct-horse-battery-staple"
ATTACKER_IP = "185.199.108.7"
OTHER_IP = "140.82.112.9"


class LoginThrottleTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user("victim", password=PASSWORD, birth_date="1990-01-01")

    def attempt(self, username, password, ip=ATTACKER_IP):
        return self.client.post(
            reverse("accounts:login"), {"username": username, "password": password}, REMOTE_ADDR=ip,
        )

    def assert_blocked(self, response):
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, site_text("auth.too_many_attempts"))
        self.assertNotIn(settings.SESSION_COOKIE_NAME, response.cookies)

    def test_repeated_failures_from_one_network_lock_that_account_for_that_network(self):
        for _ in range(LIMITS["login"]["pair"]):
            self.assertEqual(self.attempt("victim", "wrong").status_code, 200)
        self.assert_blocked(self.attempt("victim", PASSWORD))
        # 本人從別的網段登入不受影響：攻擊者鎖不住別人的帳號
        self.assertEqual(self.attempt("victim", PASSWORD, ip=OTHER_IP).status_code, 302)

    def test_blocked_attempts_do_not_reveal_whether_the_password_is_right(self):
        for _ in range(LIMITS["login"]["pair"]):
            self.attempt("victim", "wrong")

        def page(password):
            html = self.attempt("victim", password).content.decode()
            html = re.sub(r'name="csrfmiddlewaretoken" value="[^"]+"', "", html)
            # CSRF token 與 CSP nonce 每次請求都隨機；登入結果其餘內容仍須完全一致。
            return re.sub(r' nonce="[^"]+"', "", html)

        self.assertEqual(page("still-wrong"), page(PASSWORD))

    def test_a_successful_login_resets_the_account_counters(self):
        for _ in range(LIMITS["login"]["pair"] - 1):
            self.attempt("victim", "wrong")
        self.assertEqual(self.attempt("victim", PASSWORD).status_code, 302)
        self.assertFalse(is_blocked("login", identifier="victim", network="185.199.108.0"))
        self.client.logout()
        for _ in range(LIMITS["login"]["pair"] - 1):
            self.attempt("victim", "wrong")
        self.assertEqual(self.attempt("victim", PASSWORD).status_code, 302)

    def test_incomplete_form_does_not_count_as_successful_authentication(self):
        for _ in range(LIMITS["login"]["pair"] - 1):
            record_failure("login", identifier="victim", network="185.199.108.0")
        self.assertEqual(self.attempt("victim", "").status_code, 200)
        self.attempt("victim", "wrong")
        self.assert_blocked(self.attempt("victim", PASSWORD))

    def test_logged_in_password_confirmations_share_a_limit_separate_from_login(self):
        self.client.force_login(self.user)
        for _ in range(LIMITS["confirm_password"]["id"]):
            self.client.post(reverse("accounts:account"), {"form_type": "password", "old_password": "wrong"})
        response = self.client.post(reverse("accounts:deactivate"), {"password": PASSWORD, "confirm": "on"})
        self.assertContains(response, site_text("auth.too_many_attempts"))
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_active)
        self.client.logout()
        self.assertEqual(self.attempt("victim", PASSWORD).status_code, 302)

    def test_username_matching_ignores_case_and_surrounding_spaces(self):
        for _ in range(LIMITS["login"]["pair"]):
            self.attempt("  VICTIM ", "wrong")
        self.assert_blocked(self.attempt("victim", PASSWORD))

    def test_other_accounts_are_not_locked_by_one_account_s_failures(self):
        User.objects.create_user("bystander", password=PASSWORD, birth_date="1990-01-01")
        for _ in range(LIMITS["login"]["pair"]):
            self.attempt("victim", "wrong")
        self.assertEqual(self.attempt("bystander", PASSWORD).status_code, 302)

    def test_distributed_guessing_of_one_account_hits_the_account_limit(self):
        for index in range(LIMITS["login"]["id"]):
            self.attempt("victim", "wrong", ip=f"185.{index % 250}.10.7")
        self.assert_blocked(self.attempt("victim", PASSWORD, ip=OTHER_IP))

    def test_random_usernames_cannot_push_out_a_locked_account(self):
        for _ in range(LIMITS["login"]["id"]):
            record_failure("login", identifier="victim")
        for number in range(1000):
            record_failure("login", identifier=f"noise-{number}")
        self.assertTrue(is_blocked("login", identifier="victim"))

    def test_password_spraying_from_one_network_hits_the_network_limit(self):
        User.objects.create_user("target", password=PASSWORD, birth_date="1990-01-01")
        for index in range(LIMITS["login"]["net"]):
            self.attempt(f"someone-{index}", "wrong")
        self.assert_blocked(self.attempt("target", PASSWORD))
        self.assertEqual(self.attempt("target", PASSWORD, ip=OTHER_IP).status_code, 302)

    def test_private_or_proxy_addresses_do_not_share_a_network_counter(self):
        """代理沒轉送真實來源時所有人都是 127.0.0.1；不能因此讓整站被一個人鎖死。"""
        User.objects.create_user("colleague", password=PASSWORD, birth_date="1990-01-01")
        for index in range(LIMITS["login"]["net"]):
            self.attempt(f"someone-{index}", "wrong", ip="127.0.0.1")
        self.assertEqual(self.attempt("colleague", PASSWORD, ip="127.0.0.1").status_code, 302)
        self.assertEqual(request_network(self.client.get("/", REMOTE_ADDR="10.0.0.5").wsgi_request), "")
        self.assertEqual(request_network(self.client.get("/", REMOTE_ADDR=ATTACKER_IP).wsgi_request), "185.199.108.0")

    @override_settings(TRUST_PROXY_HEADERS=True)
    def test_forwarded_for_is_only_used_when_the_proxy_is_trusted(self):
        headers = {"HTTP_X_FORWARDED_FOR": f"1.2.3.4, {ATTACKER_IP}"}
        request = self.client.get("/", REMOTE_ADDR="127.0.0.1", **headers).wsgi_request
        self.assertEqual(request_network(request), "185.199.108.0")
        with override_settings(TRUST_PROXY_HEADERS=False):
            request = self.client.get("/", REMOTE_ADDR="127.0.0.1", **headers).wsgi_request
            self.assertEqual(request_network(request), "")


class AdminLoginThrottleTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.staff = User.objects.create_superuser("ops", password=PASSWORD, birth_date="1990-01-01")

    def attempt(self, password):
        return self.client.post(
            reverse("admin:login"), {"username": "ops", "password": password}, REMOTE_ADDR=ATTACKER_IP,
        )

    def test_admin_login_shares_the_same_lockout(self):
        for _ in range(LIMITS["login"]["pair"]):
            self.assertEqual(self.attempt("wrong").status_code, 200)
        response = self.attempt(PASSWORD)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, site_text("auth.too_many_attempts"))
        self.assertNotIn(settings.SESSION_COOKIE_NAME, response.cookies)

    def test_front_and_admin_failures_count_against_the_same_account(self):
        for _ in range(LIMITS["login"]["pair"]):
            self.client.post(
                reverse("accounts:login"), {"username": "ops", "password": "wrong"}, REMOTE_ADDR=ATTACKER_IP,
            )
        self.assertContains(self.attempt(PASSWORD), site_text("auth.too_many_attempts"))


class RegistrationThrottleTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        config = SiteConfiguration.get()
        config.registration_mode = SiteConfiguration.RegistrationMode.INVITE
        config.save()
        self.invite = InviteCode.objects.create(max_uses=0)
        User.objects.create_user("taken", email="taken@example.com", password=PASSWORD, birth_date="1990-01-01")

    def register(self, code, ip=ATTACKER_IP, username="newcomer", email=None):
        return self.client.post(reverse("accounts:register"), {
            "username": username, "email": email or f"{username}@example.com",
            "password1": PASSWORD, "password2": PASSWORD, "invite_code": code,
            "birth_date": "1990-01-01",
        }, REMOTE_ADDR=ip)

    def test_guessing_invite_codes_is_throttled_per_network_without_creating_accounts(self):
        for index in range(LIMITS["invite"]["net"]):
            response = self.register(f"AAAA-{index:04d}", username=f"guess-{index}")
            self.assertContains(response, site_text("auth.invite_invalid"))
        response = self.register(self.invite.code)
        self.assertContains(response, site_text("auth.too_many_attempts"))
        self.assertFalse(User.objects.filter(username="newcomer").exists())
        self.assertEqual(self.register(self.invite.code, ip=OTHER_IP, username="legit").status_code, 302)
        self.assertTrue(User.objects.filter(username="legit").exists())

    def test_valid_codes_do_not_count_as_failures(self):
        for index in range(LIMITS["invite"]["net"] + 1):
            self.assertEqual(self.register(self.invite.code, username=f"member-{index}").status_code, 302)
            self.client.logout()

    def test_email_claimed_during_registration_does_not_use_or_redisplay_the_invite(self):
        original_save = RegisterForm.save

        def competing_save(form, commit=True):
            User.objects.create_user("first-member", email="newcomer@example.com", birth_date="1990-01-01")
            return original_save(form, commit=commit)

        with patch.object(RegisterForm, "save", competing_save):
            response = self.register(self.invite.code)
        self.assertContains(response, site_text("auth.email_taken"))
        self.assertNotContains(response, self.invite.code)
        self.assertFalse(User.objects.filter(username="newcomer").exists())
        self.invite.refresh_from_db()
        self.assertEqual(self.invite.used_count, 0)

    def test_probing_existing_usernames_is_throttled_and_stops_revealing_field_errors(self):
        for _ in range(LIMITS["register"]["net"]):
            response = self.register(self.invite.code, username="taken")
            self.assertContains(response, site_text("auth.username_taken"))
        response = self.register(self.invite.code, username="taken")
        self.assertEqual(response.status_code, 429)
        self.assertContains(response, site_text("auth.too_many_attempts"), status_code=429)
        self.assertNotContains(response, site_text("auth.username_taken"), status_code=429)
        self.assertNotContains(response, site_text("auth.email_taken"), status_code=429)
        self.assertEqual(self.register(self.invite.code, ip=OTHER_IP, username="fresh").status_code, 302)

    def test_throttled_registration_refills_only_non_secret_fields_without_validating(self):
        for _ in range(LIMITS["register"]["net"]):
            self.register(self.invite.code, username="taken")
        response = self.client.post(reverse("accounts:register"), {
            "username": "taken", "email": "taken@example.com", "pen_name": "我的筆名",
            "birth_date": "1990-01-01", "password1": PASSWORD, "password2": PASSWORD, "invite_code": self.invite.code,
        }, REMOTE_ADDR=ATTACKER_IP)
        self.assertEqual(response.status_code, 429)
        form = response.context["form"]
        self.assertFalse(form.is_bound, "a throttled attempt never runs validation")
        html = response.content.decode()
        for value in ('value="taken"', 'value="taken@example.com"', 'value="我的筆名"', 'value="1990-01-01"'):
            self.assertIn(value, html)
        self.assertNotIn(PASSWORD, html)
        self.assertNotIn(self.invite.code, html)
        self.assertNotContains(response, site_text("auth.username_taken"), status_code=429)
