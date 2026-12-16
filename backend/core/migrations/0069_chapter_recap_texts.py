"""新增前情摘要的文案與 system 提示詞，保留既有後台自訂值。"""
from django.core.cache import cache
from django.db import migrations


def seed(apps, schema_editor):
    from core.prompt_defaults import CHAPTER_RECAP, DEFAULT_SYSTEM_PROMPTS
    from core.recap_defaults import RECAP_SITE_TEXTS

    alias = schema_editor.connection.alias
    rows = apps.get_model("core", "SiteText").objects.using(alias)
    for key, (description, text) in RECAP_SITE_TEXTS.items():
        rows.get_or_create(key=key, defaults={"description": description, "text": text})
    prompts = apps.get_model("core", "SystemPrompt").objects.using(alias)
    name, description, text = DEFAULT_SYSTEM_PROMPTS[CHAPTER_RECAP]
    prompts.get_or_create(
        key=CHAPTER_RECAP, defaults={"name": name, "description": description, "text": text, "sort_order": 3},
    )
    cache.delete("core.site_texts")
    cache.delete("core.system_prompts")


class Migration(migrations.Migration):
    dependencies = [("core", "0068_ai_busy_texts")]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
