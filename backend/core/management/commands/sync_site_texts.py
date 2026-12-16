"""只核對或補齊網站文案，不建立示範作品、管理員或其他營運資料。"""
from django.core.management.base import BaseCommand, CommandError

from core.defaults import DEFAULT_SITE_TEXTS, LEGACY_SITE_TEXT_KEYS
from core.models import SiteText


class Command(BaseCommand):
    help = "補齊後台缺少的網站文案，保留所有既有文字；--check 僅核對、不寫入。"

    def add_arguments(self, parser):
        parser.add_argument("--check", action="store_true", help="列出缺少的文案鍵；有缺漏時回傳失敗。")

    def handle(self, *args, **options):
        registered = set(DEFAULT_SITE_TEXTS)
        existing = set(SiteText.objects.values_list("key", flat=True))
        missing = sorted(registered - existing)
        extra = sorted(existing - registered)
        self.stdout.write(f"程式文案：{len(registered)} 筆；後台已對應：{len(registered & existing)} 筆。")
        self.stdout.write(f"其中 {len(LEGACY_SITE_TEXT_KEYS)} 筆為歷史相容鍵，目前前台已不使用。")
        if extra:
            self.stdout.write("保留的歷史或自訂鍵：" + "、".join(extra))
        if options["check"]:
            if missing:
                self.stdout.write("缺少的後台位置：\n" + "\n".join(missing))
                raise CommandError(f"缺少 {len(missing)} 筆文案，請執行 sync_site_texts 補齊。")
            self.stdout.write(self.style.SUCCESS("網站文案對應完整（未寫入資料）。"))
            return
        created = SiteText.sync_defaults()
        self.stdout.write(self.style.SUCCESS(f"已補齊 {created} 筆文案；既有內容未覆寫。"))
