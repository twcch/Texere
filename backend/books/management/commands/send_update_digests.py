"""每日 email 摘要：寄給已驗證信箱、開啟選項且確有未讀的會員；內容只有筆數與收件匣連結。

排程由 systemd 的 texere-digest.timer 每天執行一次；同一位會員 20 小時內不重寄。

    python manage.py send_update_digests [--dry-run]
"""
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db.models import Q
from django.utils import timezone

from accounts.emailing import email_enabled, public_base_url, send_digest
from books.experience_models import InboxPreference
from books.inbox import unread_count

RESEND_AFTER = timedelta(hours=20)


class Command(BaseCommand):
    help = "寄送未讀更新的每日 email 摘要"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="只列出會寄給誰，不寄信、不記錄。")

    def handle(self, *args, **options):
        if not email_enabled():
            self.stdout.write("郵件未啟用（TEXERE_EMAIL_HOST），不寄送摘要。")
            return
        base_url = public_base_url()
        if not base_url:
            self.stderr.write("未設定 TEXERE_PUBLIC_BASE_URL，信裡無法附上收件匣連結；已略過。")
            return
        cutoff = timezone.now() - RESEND_AFTER
        preferences = (
            InboxPreference.objects.filter(
                email_digest=True, user__is_active=True, user__email_verified_at__isnull=False,
            )
            .exclude(user__email="")
            .filter(Q(digest_sent_at__isnull=True) | Q(digest_sent_at__lt=cutoff))
            .select_related("user").order_by("pk")
        )
        sent = 0
        for preference in preferences:
            unread = unread_count(preference.user)
            if not unread:
                continue
            if options["dry_run"]:
                self.stdout.write(f"{preference.user.username}: {unread} 則未讀")
                continue
            if send_digest(preference.user, unread, base_url=base_url):
                InboxPreference.objects.filter(pk=preference.pk).update(digest_sent_at=timezone.now())
                sent += 1
        if not options["dry_run"]:
            self.stdout.write(self.style.SUCCESS(f"已寄出 {sent} 封摘要。"))
