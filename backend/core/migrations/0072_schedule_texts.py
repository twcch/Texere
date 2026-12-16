"""新增排程發布的文案，保留既有自訂值。"""
from django.core.cache import cache
from django.db import migrations


def seed(apps, schema_editor):
    from core.schedule_defaults import SCHEDULE_SITE_TEXTS

    rows = apps.get_model("core", "SiteText").objects.using(schema_editor.connection.alias)
    for key, (description, text) in SCHEDULE_SITE_TEXTS.items():
        rows.get_or_create(key=key, defaults={"description": description, "text": text})
    cache.delete("core.site_texts")


class Migration(migrations.Migration):
    dependencies = [("core", "0071_email_texts")]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
