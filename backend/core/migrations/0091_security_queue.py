from django.core.cache import cache
from django.db import migrations


def seed(apps, schema_editor):
    from core.queue_defaults import QUEUE_SITE_TEXTS
    from core.security_defaults import SECURITY_SITE_TEXTS

    rows = apps.get_model("core", "SiteText").objects.using(schema_editor.connection.alias)
    for key, (description, text) in (QUEUE_SITE_TEXTS | SECURITY_SITE_TEXTS).items():
        rows.get_or_create(key=key, defaults={"description": description, "text": text})
    cache.delete("core.site_texts")


class Migration(migrations.Migration):
    dependencies = [("core", "0090_studio_recovery")]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
