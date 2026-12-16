"""新增頁尾分欄標題與頁尾導覽名稱的文案，保留既有自訂值。

頁首改版後，金幣儲值、購買 credit、金幣兌換從主要導覽移到頁尾的「金幣與 credit」欄，
頁尾因此分成三欄，需要欄標題。文字寫在這裡而不是匯入 defaults，避免日後改預設值時重寫舊遷移的語意。
"""
from django.core.cache import cache
from django.db import migrations

FOOTER_TEXTS = {
    "footer.nav_label": ("頁尾：導覽區名稱（螢幕閱讀器）", "頁尾導覽"),
    "footer.col_works": ("頁尾：作品欄標題", "作品"),
    "footer.col_wallet": ("頁尾：金幣與 credit 欄標題", "金幣與 credit"),
    "footer.col_help": ("頁尾：幫助與條款欄標題", "幫助與條款"),
}


def seed(apps, schema_editor):
    rows = apps.get_model("core", "SiteText").objects.using(schema_editor.connection.alias)
    for key, (description, text) in FOOTER_TEXTS.items():
        rows.get_or_create(key=key, defaults={"description": description, "text": text})
    cache.delete("core.site_texts")


class Migration(migrations.Migration):
    dependencies = [("core", "0077_generation_guard_texts")]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
