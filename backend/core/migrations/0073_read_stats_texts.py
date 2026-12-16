"""新增閱讀統計的文案，保留既有自訂值。"""
from django.core.cache import cache
from django.db import migrations

KEYS = (
    "insights.views_7d", "insights.views_30d", "insights.readers_30d", "insights.chapter_reads", "insights.chapter",
    "insights.views", "insights.unique_readers", "insights.read_definition", "insights.no_reads",
)


def seed(apps, schema_editor):
    from core.insight_defaults import INSIGHT_SITE_TEXTS

    rows = apps.get_model("core", "SiteText").objects.using(schema_editor.connection.alias)
    for key in KEYS:
        description, text = INSIGHT_SITE_TEXTS[key]
        rows.get_or_create(key=key, defaults={"description": description, "text": text})
    cache.delete("core.site_texts")


class Migration(migrations.Migration):
    dependencies = [("core", "0072_schedule_texts")]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
