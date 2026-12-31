"""新增 18 禁作品專用的前情摘要與角色進程註記 system 提示詞，保留既有後台自訂值。"""
from django.core.cache import cache
from django.db import migrations


def seed(apps, schema_editor):
    from core.prompt_defaults import (
        CHAPTER_RECAP,
        CHAPTER_RECAP_ADULT,
        CHARACTER_AI_NOTES,
        CHARACTER_AI_NOTES_ADULT,
        DEFAULT_SYSTEM_PROMPTS,
    )

    alias = schema_editor.connection.alias
    prompts = apps.get_model("core", "SystemPrompt").objects.using(alias)
    for key, neighbour in (
        (CHARACTER_AI_NOTES_ADULT, CHARACTER_AI_NOTES),
        (CHAPTER_RECAP_ADULT, CHAPTER_RECAP),
    ):
        name, description, text = DEFAULT_SYSTEM_PROMPTS[key]
        sort_order = prompts.filter(key=neighbour).values_list("sort_order", flat=True).first() or 0
        prompts.get_or_create(
            key=key,
            defaults={"name": name, "description": description, "text": text, "sort_order": sort_order},
        )
    cache.delete("core.system_prompts")


class Migration(migrations.Migration):
    dependencies = [("core", "0087_adult_generation_layer1")]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
