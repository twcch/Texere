"""只在可信終端佈建後台驗證器，不接受命令列傳入的密碼或驗證碼。"""
import sys
import uuid
from getpass import getpass

import pyotp
from django.contrib.sessions.models import Session
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.views.decorators.debug import sensitive_variables

from accounts.admin_mfa import match_counter, protect_secret
from accounts.models import AdminAuthenticator, User


class Command(BaseCommand):
    help = "替已核身的後台使用者綁定驗證器。遺失時可加 --replace 輪替並登出全部工作階段。"

    def add_arguments(self, parser):
        parser.add_argument("username", help="既有管理員的帳號")
        parser.add_argument("--replace", action="store_true", help="確定要更換已綁定的驗證器")

    @sensitive_variables()
    def handle(self, *args, **options):
        if not sys.stdin.isatty() or not self.stdout.isatty():
            raise CommandError("請使用可信的互動式終端，不支援管線或輸出重新導向。")
        user = User.objects.filter(username=options["username"], is_active=True, is_staff=True).first()
        if user is None:
            raise CommandError("找不到已啟用的後台帳號。")
        devices = AdminAuthenticator.objects.filter(user=user)
        previous = devices.values_list("revision", flat=True).first()
        if previous and not options["replace"]:
            raise CommandError("已綁定，若已完成身分核對且須更換，請加 --replace。")
        secret = pyotp.random_base32()
        self.stdout.write(f"請在驗證器中為綴章帳號 {user.username} 手動新增下列時間型金鑰。只會顯示一次。")
        self.stdout.write(secret)
        counter = match_counter(secret, getpass("請輸入目前的六位驗證碼：").strip())
        if counter is None:
            raise CommandError("驗證失敗，未變更設定。")
        ciphertext = protect_secret(secret)
        with transaction.atomic():
            if (
                not User.objects.filter(pk=user.pk, username=user.username, is_active=True, is_staff=True).exists()
                or previous != devices.values_list("revision", flat=True).first()
            ):
                raise CommandError("管理員或驗證器狀態已變更，請重新核對。")
            AdminAuthenticator.objects.update_or_create(
                user=user, defaults={"revision": uuid.uuid4(), "secret_ciphertext": ciphertext, "last_counter": counter},
            )
            Session.objects.filter(logindevice__user=user).delete()
        self.stdout.write("綁定完成，已登出這個帳號的工作階段。請等下一組驗證碼再登入。")
