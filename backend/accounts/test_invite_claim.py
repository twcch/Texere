"""邀請碼驗證與實際佔用之間調整限額，必須以資料庫的最新規則守門。"""
from django.test import TestCase

from .models import InviteCode


class InviteClaimCurrentLimitTests(TestCase):
    def test_lowering_an_unlimited_invite_limit_applies_to_prevalidated_instances(self):
        invite = InviteCode.objects.create(max_uses=0)
        InviteCode.objects.filter(pk=invite.pk).update(max_uses=1)

        self.assertTrue(invite.claim())
        self.assertFalse(invite.claim())

        invite.refresh_from_db()
        self.assertEqual(invite.used_count, 1)

    def test_lowering_a_finite_limit_prevents_an_extra_redemption(self):
        invite = InviteCode.objects.create(max_uses=3, used_count=1)
        InviteCode.objects.filter(pk=invite.pk).update(max_uses=1)

        self.assertFalse(invite.claim())

        invite.refresh_from_db()
        self.assertEqual(invite.used_count, 1)

    def test_raising_a_limit_allows_an_instance_that_was_previously_exhausted(self):
        invite = InviteCode.objects.create(max_uses=1, used_count=1)
        InviteCode.objects.filter(pk=invite.pk).update(max_uses=2)

        self.assertTrue(invite.claim())
        self.assertFalse(invite.claim())

        invite.refresh_from_db()
        self.assertEqual(invite.used_count, 2)

    def test_removing_the_limit_allows_further_redemptions(self):
        invite = InviteCode.objects.create(max_uses=1, used_count=1)
        InviteCode.objects.filter(pk=invite.pk).update(max_uses=0)

        self.assertTrue(invite.claim())
        self.assertTrue(invite.claim())

        invite.refresh_from_db()
        self.assertEqual(invite.used_count, 3)
