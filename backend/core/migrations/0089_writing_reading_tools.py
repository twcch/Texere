"""新增工作台、長篇助手與閱讀文案，保留既有後台自訂值。"""
from django.core.cache import cache
from django.db import migrations


def seed(apps, schema_editor):
    from core.prompt_defaults import DEFAULT_SYSTEM_PROMPTS, SELECTION_EDIT, STORY_REVIEW
    from core.reading_defaults import READING_SITE_TEXTS
    from core.story_defaults import STORY_TEXTS
    from core.studio_tools_defaults import STUDIO_TOOLS_TEXTS

    alias = schema_editor.connection.alias
    rows = apps.get_model("core", "SiteText").objects.using(alias)
    for key, (description, text) in (STUDIO_TOOLS_TEXTS | STORY_TEXTS | READING_SITE_TEXTS).items():
        rows.get_or_create(key=key, defaults={"description": description, "text": text})
    prompts = apps.get_model("core", "SystemPrompt").objects.using(alias)
    for key in (STORY_REVIEW, SELECTION_EDIT):
        name, description, text = DEFAULT_SYSTEM_PROMPTS[key]
        prompts.get_or_create(key=key, defaults={"name": name, "description": description, "text": text})
    cache.delete_many(["core.site_texts", "core.system_prompts"])


class Migration(migrations.Migration):
    dependencies = [("core", "0088_adult_memory_prompts")]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
