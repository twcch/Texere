from django.core.management.base import BaseCommand

from core.outbox import drain_mail
from ops.metrics import save_sample


class Command(BaseCommand):
    help = "更新營運彙總並寄出排隊通知。"

    def handle(self, **options):
        try:
            save_sample()
        finally:
            sent, failed = drain_mail()
            self.stdout.write(f"已寄 {sent} 封，失敗 {failed} 封。")
