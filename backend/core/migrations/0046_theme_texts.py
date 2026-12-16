"""補上全站外觀選項文案，保留後台已設定的內容。"""
from django.core.cache import cache
from django.db import migrations

TEXTS = {
    "ui.theme_label": ("全站外觀：選單名稱", "外觀模式"),
    "ui.theme_auto": ("全站外觀：跟隨系統", "跟隨系統"),
    "ui.theme_light": ("全站外觀：淺色", "淺色"),
    "ui.theme_dark": ("全站外觀：深色", "深色"),
}


def seed_texts(apps, schema_editor):
    SiteText = apps.get_model("core", "SiteText")
    for key, (description, text) in TEXTS.items():
        SiteText.objects.using(schema_editor.connection.alias).get_or_create(
            key=key, defaults={"description": description, "text": text},
        )
    cache.delete("core.site_texts")


class Migration(migrations.Migration):
    dependencies = [("core", "0045_reading_and_export_texts")]
    operations = [migrations.RunPython(seed_texts, migrations.RunPython.noop)]
