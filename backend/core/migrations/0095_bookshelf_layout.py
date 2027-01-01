from django.core.cache import cache
from django.db import migrations


def seed(apps, schema_editor):
    from core.reading_defaults import READING_SITE_TEXTS

    key = "shelf.bookcase"
    description, text = READING_SITE_TEXTS[key]
    rows = apps.get_model("core", "SiteText").objects.using(schema_editor.connection.alias)
    rows.get_or_create(key=key, defaults={"description": description, "text": text})
    cache.delete("core.site_texts")


class Migration(migrations.Migration):
    dependencies = [("core", "0094_express_scenery")]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
