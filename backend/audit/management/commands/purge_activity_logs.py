"""依保留天數清除過期的活動紀錄。

活動紀錄每個請求都寫一筆（含讀取與匿名訪客），不清理會無限成長並拖慢後台查詢。
credit、禮包購買與付款訂單的帳本是另外的資料表，不在清除範圍。建議與 purge_ai_logs 一起每天排程：

    python manage.py purge_activity_logs

天數取自「全站設定 → 活動紀錄保留天數」；設 0 表示永久保留，指令不會刪任何東西。
"""
from django.core.management.base import BaseCommand
from django.utils import timezone

from audit.models import ActivityLog
from core.models import SiteConfiguration

BATCH_SIZE = 1000


class Command(BaseCommand):
    """`manage.py purge_activity_logs`：把過期的活動紀錄分批刪掉。"""

    help = "清除超過保留天數的活動紀錄（帳本不受影響）"

    def add_arguments(self, parser):
        """--days 覆寫全站設定；--dry-run 只數不刪。"""
        parser.add_argument("--days", type=int, default=None, help="覆寫全站設定的保留天數；0 表示不刪。")
        parser.add_argument("--dry-run", action="store_true", help="只顯示會刪掉幾筆，不實際刪除。")

    def handle(self, *args, **options):
        days = options["days"]
        if days is None:
            days = SiteConfiguration.get().activity_log_retention_days
        if days <= 0:
            self.stdout.write("保留天數為 0（永久保留），不清除任何活動紀錄。")
            return
        cutoff = timezone.now() - timezone.timedelta(days=days)
        stale = ActivityLog.objects.filter(created_at__lt=cutoff)
        if options["dry_run"]:
            self.stdout.write(f"（試跑）{cutoff:%Y-%m-%d %H:%M} 之前共 {stale.count()} 筆活動紀錄會被清除。")
            return
        # 分批刪：Django 的 delete() 會先把 pk 全載進記憶體，數十萬筆時會撐爆這支指令。
        deleted = 0
        while True:
            batch = list(stale.order_by("pk").values_list("pk", flat=True)[:BATCH_SIZE])
            if not batch:
                break
            deleted += ActivityLog.objects.filter(pk__in=batch).delete()[0]
        self.stdout.write(self.style.SUCCESS(f"已清除 {deleted} 筆活動紀錄（{cutoff:%Y-%m-%d %H:%M} 之前）。"))
