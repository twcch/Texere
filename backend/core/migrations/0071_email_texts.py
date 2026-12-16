"""新增郵件管道的文案，保留既有自訂值。"""
from django.core.cache import cache
from django.db import migrations


def seed(apps, schema_editor):
    from core.email_defaults import EMAIL_SITE_TEXTS

    rows = apps.get_model("core", "SiteText").objects.using(schema_editor.connection.alias)
    for key, (description, text) in EMAIL_SITE_TEXTS.items():
        rows.get_or_create(key=key, defaults={"description": description, "text": text})
    cache.delete("core.site_texts")


class Migration(migrations.Migration):
    dependencies = [("core", "0070_account_lifecycle_texts")]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
