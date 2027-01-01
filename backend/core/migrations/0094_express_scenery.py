from django.core.cache import cache
from django.db import migrations


def seed(apps, schema_editor):
    from core.reading_ticket_defaults import EXPRESS_SCENERY_TEXTS

    rows = apps.get_model("core", "SiteText").objects.using(schema_editor.connection.alias)
    for key, (description, text) in EXPRESS_SCENERY_TEXTS.items():
        rows.get_or_create(key=key, defaults={"description": description, "text": text})
    cache.delete("core.site_texts")


class Migration(migrations.Migration):
    dependencies = [("core", "0093_reading_ticket")]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
