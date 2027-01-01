"""以部署環境共用的離線工具建立、驗證或解開綴章整站備份。"""
import os
import subprocess
import sys
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone


def private_target(path):
    target = Path(path).expanduser().absolute()
    for public in (settings.MEDIA_ROOT, settings.STATIC_ROOT, *settings.STATICFILES_DIRS):
        if target.resolve().is_relative_to(Path(public).resolve()):
            raise CommandError("備份與還原目標不得放在公開目錄。")
    if target.exists() or target.is_symlink():
        raise CommandError("目標已存在，請另選新路徑。")
    return target


class Command(BaseCommand):
    help = "建立含 SQLite、封面與頭像的 ZIP。設定 TEXERE_BACKUP_IDENTITY 時以 age 加密。"
    # 在資料庫損壞或不存在時，也必須能驗證、解開備份。
    requires_system_checks = []

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--output", metavar="ZIP", help="指定新備份檔名（預設在 data/backups/site）")
        mode.add_argument("--verify", metavar="BACKUP", help="核對整份 ZIP 或單檔 SQLite 備份")
        mode.add_argument("--drill", metavar="ZIP", help="暫存解開、回讀整份備份並核對網站資料表和媒體")
        mode.add_argument("--restore", nargs=2, metavar=("BACKUP", "DIR"), help="解開到尚不存在的目錄")

    def handle(self, *args, **options):
        helper = settings.PROJECT_ROOT / "deploy/texere-sqlite.py"
        command = [sys.executable, "-I", str(helper)]
        target = None
        if options["verify"]:
            command.extend(["verify", options["verify"]])
        elif options["drill"]:
            command.extend(["drill", options["drill"]])
        elif options["restore"]:
            archive, directory = options["restore"]
            command.extend(["restore", archive, str(private_target(directory))])
        else:
            filename = timezone.now().strftime("site-%Y%m%dT%H%M%S%fZ.zip")
            target = private_target(options["output"] or settings.DATA_DIR / "backups" / "site" / filename)
            if os.environ.get("TEXERE_BACKUP_IDENTITY"):
                if target.suffix != ".age":
                    target = private_target(str(target) + ".age")
                if not target.name.endswith(".zip.age"):
                    raise CommandError("加密完整備份請使用 .zip.age 副檔名。")
            elif target.suffix.lower() != ".zip":
                raise CommandError("完整備份請使用 .zip 副檔名，加密請設定 TEXERE_BACKUP_IDENTITY。")
            if not options["output"]:
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            database = settings.DATABASES["default"]["NAME"]
            command.extend(["create", str(database), str(settings.MEDIA_ROOT), str(target)])

        result = subprocess.run(command, capture_output=True, text=True)
        if result.returncode:
            raise CommandError(result.stderr.strip() or "備份工具未能完成。")
        if result.stderr:
            self.stderr.write(result.stderr.strip())
        self.stdout.write(result.stdout.strip())
        if target is not None:
            self.stdout.write(f"完整備份已建立於 {target}")
