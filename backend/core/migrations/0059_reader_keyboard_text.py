"""新增閱讀頁鍵盤切換章節的提示文案，保留後台自訂值。"""
from django.core.cache import cache
from django.db import migrations

TEXTS = {"reader.keyboard_hint": ("閱讀：鍵盤切換章節提示", "鍵盤 ← → 可切換上一章／下一章。")}


def seed_texts(apps, schema_editor):
    rows = apps.get_model("core", "SiteText").objects.using(schema_editor.connection.alias)
    for key, (description, text) in TEXTS.items():
        rows.get_or_create(key=key, defaults={"description": description, "text": text})
    cache.delete("core.site_texts")


class Migration(migrations.Migration):
    dependencies = [("core", "0058_chapter_comment_texts")]
    operations = [migrations.RunPython(seed_texts, migrations.RunPython.noop)]
