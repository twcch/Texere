"""新增帳號停用、個資匯出與匿名化的文案，保留既有自訂值。"""
from django.core.cache import cache
from django.db import migrations


def seed(apps, schema_editor):
    from core.account_lifecycle_defaults import ACCOUNT_LIFECYCLE_SITE_TEXTS

    rows = apps.get_model("core", "SiteText").objects.using(schema_editor.connection.alias)
    for key, (description, text) in ACCOUNT_LIFECYCLE_SITE_TEXTS.items():
        rows.get_or_create(key=key, defaults={"description": description, "text": text})
    cache.delete("core.site_texts")


class Migration(migrations.Migration):
    dependencies = [("core", "0069_chapter_recap_texts")]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
