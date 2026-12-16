"""人工受理不驗證帳號存在、不改登入或帳務；重送與主持均可追溯。"""
import importlib
import uuid
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.admin.models import LogEntry
from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.db import DatabaseError
from django.test import Client, TestCase
from django.urls import reverse

from audit.models import ActivityLog
from core.models import SiteText
from core.recovery_journey_defaults import RECOVERY_JOURNEY_TEXTS

from .models import RecoveryRequest, User
from .support import owner_digest, submit_request, transition_request
from .throttle import record_failure


class SupportRequestTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.url = reverse('accounts:recovery_request')
        self.user = User.objects.create_user(username='support-owner', password='Original-strong-913!',
                                            birth_date='1990-01-01', credits=47)

    def data(self, **extra):
        return {'account_name': self.user.username, 'contact_email': 'reply@example.com',
                'details': '無法登入\n請協助確認', 'request_key': str(uuid.uuid4()), **extra}

    def test_public_request_and_receipt_do_not_reveal_membership_or_change_account(self):
        before = list(User.objects.values())
        for name in [self.user.username, 'nonexistent-account']:
            data = self.data(account_name=name)
            response = self.client.post(self.url, data, follow=True)
            self.assertContains(response, '已收到申請')
            self.assertNotContains(response, data['contact_email'])
            self.assertNotContains(response, name)
            self.assertNotIn('_auth_user_id', self.client.session)
            self.assertIn('no-store', response.headers['Cache-Control'])
            self.assertIn('noindex', response.headers['X-Robots-Tag'])
        self.assertEqual(list(User.objects.values()), before)
        self.assertFalse(self.user.transactions.exists())
        self.assertFalse(self.user.support_pack_purchases.exists())
        events = ActivityLog.objects.filter(action='account.recovery_requested')
        self.assertEqual(events.count(), 2)
        for event in events:
            self.assertNotIn('reply@example.com', str(event.details))
            self.assertNotIn(self.user.username, event.target_repr)

    def test_replay_same_session_keeps_one_case_and_different_content_renews_key(self):
        data = self.data()
        self.client.post(self.url, data)
        row = RecoveryRequest.objects.get()
        self.client.post(self.url, data)
        self.assertEqual(RecoveryRequest.objects.count(), 1)
        self.assertEqual(self.client.session['recovery_request_receipt'], str(row.reference))
        response = self.client.post(self.url, {**data, 'details': '不同內容'})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.context['form']['details'].value(), '不同內容')
        self.assertNotEqual(str(response.context['form']['request_key'].value()), data['request_key'])
        other = Client().post(self.url, data)
        self.assertEqual(other.status_code, 409)
        self.assertNotContains(other, str(row.reference), status_code=409)

    def test_invalid_and_long_forms_preserve_original_without_storage_or_truncation(self):
        data = self.data(details='長' * 2001, contact_email='invalid')
        response = self.client.post(self.url, data)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.context['form']['details'].value(), data['details'])
        self.assertContains(response, 'data-char-limit="2000"', status_code=400)
        self.assertNotContains(response, 'maxlength="2000"', status_code=400)
        self.assertFalse(RecoveryRequest.objects.exists())
        self.assertNotIn('details', self.client.session)
        self.assertNotIn(data['details'], response.url if hasattr(response, 'url') else '')

    def test_throttle_and_database_failure_keep_valid_key_and_allow_safe_retry(self):
        data = self.data()
        for _ in range(5):
            record_failure('recovery_request', identifier=data['contact_email'])
        response = self.client.post(self.url, data)
        self.assertEqual(response.status_code, 429)
        self.assertEqual(str(response.context['form']['request_key'].value()), data['request_key'])
        cache.clear()
        with patch('accounts.support.log_event', return_value=None):
            response = self.client.post(self.url, data)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(str(response.context['form']['request_key'].value()), data['request_key'])
        self.assertFalse(RecoveryRequest.objects.exists())
        self.client.post(self.url, data)
        self.assertEqual(RecoveryRequest.objects.count(), 1)

    def test_csrf_required_and_receipt_is_not_shared_between_sessions(self):
        self.assertEqual(Client(enforce_csrf_checks=True).post(self.url, self.data()).status_code, 403)
        self.client.post(self.url, self.data())
        self.assertNotContains(Client().get(self.url), str(RecoveryRequest.objects.get().reference))
        self.assertContains(self.client.get(reverse('accounts:recovery')), self.url)
        self.client.force_login(self.user)
        User.objects.filter(pk=self.user.pk).update(birth_date=None)
        self.assertEqual(self.client.get(self.url).status_code, 200)

    def test_admin_actions_require_permission_keep_original_and_audit_atomically(self):
        row = submit_request(owner=owner_digest('session'), network='', **self.data(request_key=uuid.uuid4()))
        staff = User.objects.create_user(username='support-staff', is_staff=True, birth_date='1990-01-01')
        with self.assertRaises(PermissionDenied):
            transition_request(row, user=staff, status='reviewing')
        staff.user_permissions.add(Permission.objects.get(codename='change_recoveryrequest'))
        staff = User.objects.get(pk=staff.pk)
        self.client.force_login(staff)
        url = reverse('admin:accounts_recoveryrequest_changelist')
        data = {'action': 'begin_review', '_selected_action': [str(row.pk)]}
        with patch('accounts.support_admin.RecoveryRequestAdmin.log_change', side_effect=DatabaseError('log failed')):
            with self.assertRaises(DatabaseError):
                self.client.post(url, data)
        row.refresh_from_db()
        self.assertEqual(row.status, 'pending')
        self.assertFalse(ActivityLog.objects.filter(action='account.recovery_request_updated').exists())
        self.client.post(url, data)
        row.refresh_from_db()
        self.assertEqual(row.status, 'reviewing')
        self.assertTrue(LogEntry.objects.filter(object_id=str(row.pk), content_type__model='recoveryrequest').exists())
        self.assertEqual(self.client.post(reverse('admin:accounts_recoveryrequest_change', args=[row.pk]),
                                         {'account_name': 'tamper'}).status_code, 403)
        self.assertEqual(RecoveryRequest.objects.get().account_name, self.user.username)
        self.assertFalse(transition_request(row, user=staff, status='pending'))

    def test_text_migration_keeps_custom_values_and_matches_defaults(self):
        module = importlib.import_module('core.migrations.0066_recovery_journey_texts')
        self.assertEqual(module.TEXTS, RECOVERY_JOURNEY_TEXTS)
        SiteText.objects.update_or_create(key='support.help', defaults={'description': 'custom', 'text': '自訂說明'})
        from django.apps import apps
        from django.db import connection
        module.seed(apps, SimpleNamespace(connection=connection))
        self.assertEqual(SiteText.objects.get(key='support.help').text, '自訂說明')
