"""systemd OnFailure 通知。無需查詢資料庫，不附帶日誌或設定。"""
import re

from django.conf import settings
from django.core.mail import mail_admins
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "通知管理員排程失敗"
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument("unit")

    def handle(self, unit, **options):
        if not re.fullmatch(r"texere(?:-[a-z-]+)?\.service", unit):
            raise CommandError("未知工作名稱。")
        if not settings.ADMINS or not settings.EMAIL_HOST:
            raise CommandError("請設定管理者信箱及 SMTP 主機。")
        mail_admins(f"Texere 背景工作失敗 {unit}", f"請在主機執行 systemctl status {unit} 核對狀態。")
