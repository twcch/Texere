"""正式後台驗證、工作階段輪換、登入通知與遠端登出。"""
from datetime import timedelta
from io import StringIO
from time import time
from unittest.mock import patch
from uuid import uuid4

import pyotp
from django.apps import apps
from django.contrib.sessions.models import Session
from django.core import mail
from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .admin_mfa import protect_secret
from .models import AdminAuthenticator, LoginDevice, SecurityNotice, User
from .security import COOKIE, GRANT


class AccountSecurityBase(TestCase):
    password = "Moonlit-Account-2027!"
    username = "member-a"

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user(
            self.username, email="member-a@example.org", password=self.password,
            email_verified_at=timezone.now(), birth_date="1990-01-01",
        )
        self.credentials = {"username": self.username, "password": self.password}


@override_settings(ADMIN_MFA_REQUIRED=True)
class AdminMfaTests(AccountSecurityBase):
    def setUp(self):
        super().setUp()
        self.user.is_staff = self.user.is_superuser = True
        self.user.save()
        self.index = reverse("admin:index")
        self.verify = reverse("accounts:admin_verify")
        self.secret = pyotp.random_base32()
        self.auth = AdminAuthenticator.objects.create(
            user=self.user, secret_ciphertext=protect_secret(self.secret), last_counter=0,
        )
        self.client.force_login(self.user)
        self.code = pyotp.TOTP(self.secret).now()

    def confirm(self, **data):
        return self.client.post(self.verify, {"password": self.password, "otp": self.code, **data})

    def test_frontend_and_admin_login_both_require_a_second_step(self):
        for route in ("accounts:login", "admin:login"):
            with self.subTest(route=route):
                self.client.logout()
                self.client.post(reverse(route), self.credentials)
                response = self.client.get(self.index)
                self.assertEqual(response.status_code, 302)
                self.assertTrue(response.url.startswith(self.verify))
                self.assertNotIn(GRANT, self.client.session)
                self.assertIn("no-store", self.client.get(self.verify)["Cache-Control"])

    def test_password_and_new_totp_required_and_session_rotates(self):
        before = self.client.session.session_key
        response = self.confirm(password="private-invalid")
        self.assertNotContains(response, "private-invalid")
        self.assertNotContains(response, self.code)
        self.assertNotIn(GRANT, self.client.session)
        target = reverse("admin:accounts_user_changelist")
        self.assertRedirects(self.confirm(next=target), target)
        self.assertNotEqual(before, self.client.session.session_key)
        self.assertFalse(Session.objects.filter(pk=before).exists())
        self.assertEqual(LoginDevice.objects.filter(user=self.user).count(), 1)
        self.assertEqual(self.client.get(self.index).status_code, 200)
        self.client.logout()
        self.client.force_login(self.user)
        self.assertEqual(self.confirm().status_code, 200)
        self.assertNotIn(GRANT, self.client.session)

    def test_expired_write_grant_protects_admin_changes_without_replaying_them(self):
        self.assertRedirects(self.confirm(next="https://outside.example.org/"), self.index)
        session = self.client.session
        session[GRANT]["issued"] = int(time()) - 601
        session.save()
        self.assertEqual(self.client.get(self.index).status_code, 200)
        url = reverse("admin:accounts_user_change", args=[self.user.pk])
        response = self.client.post(url, {"username": "new-value"})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith(self.verify))
        self.assertNotIn("new-value", response.url)
        self.user.refresh_from_db()
        self.assertEqual(self.user.username, self.username)
        session[GRANT]["issued"] = int(time()) - 14401
        session.save()
        self.assertTrue(self.client.get(self.index).url.startswith(self.verify))

    def test_replacement_or_missing_authenticator_prevents_old_grants(self):
        self.assertRedirects(self.confirm(), self.index)
        AdminAuthenticator.objects.filter(pk=self.user.pk).update(revision=uuid4())
        self.assertTrue(self.client.get(self.index).url.startswith(self.verify))
        self.auth.delete()
        self.assertContains(self.client.get(self.verify), "尚未設定驗證器")
        self.assertEqual(self.confirm().status_code, 200)
        self.assertFalse(AdminAuthenticator.objects.exists())
        self.assertTrue(self.client.get(self.index).url.startswith(self.verify))

    def test_bad_codes_blocked_and_alerted_even_after_frontend_relogin(self):
        for _ in range(5):
            self.confirm(otp="invalid")
        self.client.logout()
        self.client.force_login(self.user)
        self.assertEqual(self.confirm().status_code, 200)
        self.assertNotIn(GRANT, self.client.session)
        self.assertTrue(SecurityNotice.objects.filter(user=self.user, kind=SecurityNotice.Kind.FAILED_MFA).exists())

    def test_nonstaff_unavailable_and_post_requires_csrf(self):
        ordinary = User.objects.create_user("ordinary", birth_date="1990-01-01")
        self.client.force_login(ordinary)
        self.assertEqual(self.client.get(self.verify).status_code, 404)
        protected = Client(enforce_csrf_checks=True)
        protected.force_login(self.user)
        self.assertEqual(protected.post(self.verify, self.credentials).status_code, 403)

    def test_cli_requires_terminal_confirmation_and_rotates_credentials(self):
        cli = "accounts.management.commands.enroll_admin_mfa"
        with self.assertRaises(CommandError):
            call_command("enroll_admin_mfa", self.username, replace=True, stdout=StringIO())
        new_secret = pyotp.random_base32()
        output = StringIO()
        output.isatty = lambda: True
        with (
            patch(cli + ".sys.stdin.isatty", return_value=True),
            patch(cli + ".pyotp.random_base32", return_value=new_secret),
            patch(cli + ".getpass", side_effect=["invalid", pyotp.TOTP(new_secret).now()]),
        ):
            with self.assertRaises(CommandError):
                call_command("enroll_admin_mfa", self.username, stdout=output)
            with self.assertRaises(CommandError):
                call_command("enroll_admin_mfa", self.username, replace=True, stdout=output)
            old_revision = self.auth.revision
            self.auth.refresh_from_db()
            self.assertEqual(self.auth.revision, old_revision)
            call_command("enroll_admin_mfa", self.username, replace=True, stdout=output)
        self.auth.refresh_from_db()
        self.assertNotEqual(old_revision, self.auth.revision)
        self.assertNotIn(new_secret.encode(), self.auth.secret_ciphertext)
        self.assertFalse(LoginDevice.objects.filter(user=self.user).exists())
        self.assertNotIn("_auth_user_id", self.client.session)


@override_settings(EMAIL_ENABLED=True, BACKGROUND_MAIL=False)
class LoginDeviceTests(AccountSecurityBase):
    def setUp(self):
        super().setUp()
        self.login = reverse("accounts:login")
        self.logout = reverse("accounts:logout")
        self.devices = reverse("accounts:devices")
        self.revoke_all = reverse("accounts:revoke_others")

    def test_only_own_other_session_can_be_revoked(self):
        other = Client()
        other.force_login(self.user)
        self.client.force_login(self.user)
        stranger = User.objects.create_user("stranger", birth_date="1990-01-01")
        unused = Client()
        unused.force_login(stranger)
        response = self.client.get(self.devices)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["devices"]), 2)
        self.assertEqual(sum(d["current"] for d in response.context["devices"]), 1)
        for client in (self.client, other, unused):
            self.assertNotContains(response, client.session.session_key)

        def endpoint(client):
            device = LoginDevice.objects.get(session_id=client.session.session_key)
            return reverse("accounts:revoke_device", args=[device.pk])

        self.assertEqual(self.client.post(endpoint(unused)).status_code, 404)
        self.assertEqual(self.client.post(endpoint(self.client)).status_code, 404)
        self.assertEqual(self.client.get(endpoint(other)).status_code, 405)
        self.assertRedirects(self.client.post(endpoint(other)), self.devices)
        self.assertEqual(other.get(self.devices).status_code, 302)
        self.assertEqual(unused.get(self.devices).status_code, 200)
        self.assertEqual(self.client.get(self.devices).status_code, 200)

    def test_sign_out_all_others_excludes_current_and_expired_from_list(self):
        self.client.force_login(self.user)
        clients = [Client(), Client()]
        for client in clients:
            client.force_login(self.user)
        Session.objects.filter(pk=clients[0].session.session_key).update(expire_date=timezone.now() - timedelta(hours=1))
        self.assertEqual(len(self.client.get(self.devices).context["devices"]), 2)
        self.assertRedirects(self.client.post(self.revoke_all), self.devices)
        self.assertEqual(LoginDevice.objects.count(), 1)
        self.assertEqual(clients[1].get(self.devices).status_code, 302)
        self.assertEqual(self.client.get(self.devices).status_code, 200)

    def test_new_device_and_changed_network_notices_are_limited_and_masked(self):
        args = {"REMOTE_ADDR": "185.199.108.7", "HTTP_USER_AGENT": "Example Macintosh Chrome/123 secret-agent"}
        self.client.post(self.login, self.credentials, **args)
        self.assertEqual(len(mail.outbox), 1)
        self.assertTrue(self.client.cookies[COOKIE]["httponly"])
        response = self.client.get(self.devices)
        self.assertContains(response, "Mac · Chrome")
        self.assertContains(response, "185.199.108.0/24")
        self.assertNotContains(response, "185.199.108.7")
        self.assertNotContains(response, "secret-agent")
        self.client.post(self.logout)
        self.client.post(self.login, self.credentials, **args)
        self.assertEqual(len(mail.outbox), 1)
        self.client.post(self.logout)
        args["REMOTE_ADDR"] = "140.82.112.9"
        self.client.post(self.login, self.credentials, **args)
        self.assertEqual(len(mail.outbox), 2)
        self.assertIn("不同網段登入", mail.outbox[1].subject)
        Client().post(self.login, self.credentials)
        self.assertEqual(len(mail.outbox), 2)

    def test_repeated_failure_alerts_without_sending_to_unverified_address(self):
        User.objects.filter(pk=self.user.pk).update(email_verified_at=None)
        for _ in range(6):
            self.client.post(self.login, {**self.credentials, "password": "incorrect"})
        self.assertEqual(len(mail.outbox), 0)
        self.assertEqual(SecurityNotice.objects.filter(user=self.user, kind=SecurityNotice.Kind.FAILED_LOGINS).count(), 1)

    def test_old_sessions_become_manageable_after_migration(self):
        from importlib import import_module

        migration = import_module("accounts.migrations.0018_account_security")
        self.client.force_login(self.user)
        LoginDevice.objects.all().delete()
        anonymous = Client().session
        anonymous["guest"] = True
        anonymous.save()
        migration.register_existing_devices(apps, connection.schema_editor(atomic=False))
        self.assertEqual(LoginDevice.objects.count(), 1)
        self.assertContains(self.client.get(self.devices), "既有登入")
