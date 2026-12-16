"""新增章節生成重複迴圈自動停止的文案，保留既有自訂值。"""
from django.core.cache import cache
from django.db import migrations


def seed(apps, schema_editor):
    from core.generation_guard_defaults import GENERATION_GUARD_SITE_TEXTS

    rows = apps.get_model("core", "SiteText").objects.using(schema_editor.connection.alias)
    for key, (description, text) in GENERATION_GUARD_SITE_TEXTS.items():
        rows.get_or_create(key=key, defaults={"description": description, "text": text})
    cache.delete("core.site_texts")


class Migration(migrations.Migration):
    dependencies = [("core", "0076_sample_texts")]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
