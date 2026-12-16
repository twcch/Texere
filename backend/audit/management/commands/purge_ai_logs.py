"""依保留天數清除 AI 呼叫記錄鏈。

記錄鏈保存的是完整提示詞與模型輸出，會隨使用量持續長大，也是最敏感的一張表。
建議用 cron 每天跑一次：

    python manage.py purge_ai_logs

天數取自「全站設定 → AI 記錄鏈保留天數」；設 0 表示永久保留，指令不會刪任何東西。
"""
from django.core.management.base import BaseCommand
from django.utils import timezone

from audit.models import AiCallLog
from core.models import SiteConfiguration


class Command(BaseCommand):
    """`manage.py purge_ai_logs`：把過期的 AI 呼叫記錄刪掉。"""

    help = "清除超過保留天數的 AI 呼叫記錄鏈"

    def add_arguments(self, parser):
        """--days 覆寫全站設定；--dry-run 只數不刪，排程上線前先確認範圍。"""
        parser.add_argument(
            "--days",
            type=int,
            default=None,
            help="覆寫全站設定的保留天數；0 表示不刪。",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="只顯示會刪掉幾筆，不實際刪除。",
        )

    def handle(self, *args, **options):
        """算出截止時間，分批刪除。

        分批而不是一次 delete()：Django 會把要刪的 pk 全部載進記憶體，
        累積數十萬筆時足以撐爆這支指令。
        """
        days = options["days"]
        if days is None:
            days = SiteConfiguration.get().ai_log_retention_days
        if days <= 0:
            self.stdout.write("保留天數為 0（永久保留），不清除任何記錄。")
            return

        cutoff = timezone.now() - timezone.timedelta(days=days)
        stale = AiCallLog.objects.filter(created_at__lt=cutoff)
        count = stale.count()
        if options["dry_run"]:
            self.stdout.write(f"（試跑）{cutoff:%Y-%m-%d %H:%M} 之前共 {count} 筆會被清除。")
            return
        # 大量刪除時 Django 會把 pk 全載進記憶體，分批走避免一次撐爆
        deleted = 0
        while True:
            batch = list(stale.values_list("pk", flat=True)[:1000])
            if not batch:
                break
            deleted += AiCallLog.objects.filter(pk__in=batch).delete()[0]
        self.stdout.write(
            self.style.SUCCESS(f"已清除 {deleted} 筆（{cutoff:%Y-%m-%d %H:%M} 之前）。")
        )
