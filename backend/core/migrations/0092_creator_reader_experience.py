from django.core.cache import cache
from django.db import migrations


def seed(apps, schema_editor):
    from core.creator_experience_defaults import CREATOR_EXPERIENCE_DEFAULTS
    from core.defaults import DEFAULT_SITE_TEXTS
    from core.discovery_experience_defaults import DISCOVERY_EXPERIENCE_DEFAULTS
    from core.reading_experience_defaults import PREVIOUS_INBOX_LIMIT, READING_EXPERIENCE_DEFAULTS
    from core.writing_experience_defaults import WRITING_EXPERIENCE_DEFAULTS

    rows = apps.get_model("core", "SiteText").objects.using(schema_editor.connection.alias)
    texts = (CREATOR_EXPERIENCE_DEFAULTS | DISCOVERY_EXPERIENCE_DEFAULTS |
             READING_EXPERIENCE_DEFAULTS | WRITING_EXPERIENCE_DEFAULTS)
    for key, (description, text) in texts.items():
        rows.get_or_create(key=key, defaults={"description": description, "text": text})
    rows.filter(key="inbox.limit", text=PREVIOUS_INBOX_LIMIT).update(text=DEFAULT_SITE_TEXTS["inbox.limit"][1])
    cache.delete("core.site_texts")


class Migration(migrations.Migration):
    dependencies = [("core", "0091_security_queue")]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
