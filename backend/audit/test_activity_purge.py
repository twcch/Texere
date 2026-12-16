"""活動紀錄的保留天數：只清過期列，0 表示永久保留，預設值取自全站設定。"""
from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from core.models import SiteConfiguration

from .models import ActivityLog
from .services import log_event


def _aged(days):
    row = log_event(action="test.retention", description="保留測試", category=ActivityLog.Category.NAVIGATION)
    ActivityLog.objects.filter(pk=row.pk).update(created_at=timezone.now() - timezone.timedelta(days=days))
    return row.pk


class ActivityLogPurgeTests(TestCase):
    def setUp(self):
        # 全站設定走程序內快取；上一個測試改過的設定不能留到下一個測試。
        cache.clear()
        self.addCleanup(cache.clear)

    def test_default_retention_is_180_days(self):
        self.assertEqual(SiteConfiguration.get().activity_log_retention_days, 180)

    def test_purge_command_removes_only_expired_rows(self):
        fresh, stale = _aged(10), _aged(120)
        call_command("purge_activity_logs", days=90, verbosity=0)
        self.assertEqual(list(ActivityLog.objects.values_list("pk", flat=True)), [fresh])
        self.assertFalse(ActivityLog.objects.filter(pk=stale).exists())

    def test_zero_means_keep_forever(self):
        stale = _aged(999)
        call_command("purge_activity_logs", days=0, verbosity=0)
        self.assertTrue(ActivityLog.objects.filter(pk=stale).exists())

    def test_command_uses_site_configuration_when_days_not_given(self):
        config = SiteConfiguration.get()
        config.activity_log_retention_days = 30
        config.save()
        kept, gone = _aged(20), _aged(40)
        call_command("purge_activity_logs", verbosity=0)
        self.assertTrue(ActivityLog.objects.filter(pk=kept).exists())
        self.assertFalse(ActivityLog.objects.filter(pk=gone).exists())

    def test_dry_run_counts_without_deleting(self):
        stale = _aged(400)
        call_command("purge_activity_logs", days=90, dry_run=True, verbosity=0)
        self.assertTrue(ActivityLog.objects.filter(pk=stale).exists())
