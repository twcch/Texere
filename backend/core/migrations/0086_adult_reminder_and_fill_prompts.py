"""新增 18 禁作品的章節生成結尾提醒與 AI 補完補充要求兩則 system 提示詞，保留既有後台自訂值。"""
from django.core.cache import cache
from django.db import migrations


def seed(apps, schema_editor):
    from core.prompt_defaults import (
        CHAPTER_GENERATE_ADULT,
        CHAPTER_GENERATE_ADULT_REMINDER,
        DEFAULT_SYSTEM_PROMPTS,
        PROMPT_FILL,
        PROMPT_FILL_ADULT,
    )

    alias = schema_editor.connection.alias
    prompts = apps.get_model("core", "SystemPrompt").objects.using(alias)
    # 與緊鄰的那一則同一個排序值：清單依 (sort_order, key) 排，新列自然接在它後面；
    # 下一次 bootstrap 的 sync_defaults 會再依程式宣告順序重編號。
    for key, neighbour in ((CHAPTER_GENERATE_ADULT_REMINDER, CHAPTER_GENERATE_ADULT), (PROMPT_FILL_ADULT, PROMPT_FILL)):
        name, description, text = DEFAULT_SYSTEM_PROMPTS[key]
        sort_order = prompts.filter(key=neighbour).values_list("sort_order", flat=True).first() or 0
        prompts.get_or_create(
            key=key,
            defaults={"name": name, "description": description, "text": text, "sort_order": sort_order},
        )
    cache.delete("core.system_prompts")


class Migration(migrations.Migration):
    dependencies = [("core", "0085_adult_generation_prompt")]
    # 倒退時保留這兩列：可能已被營運端改寫，舊版程式不讀這兩個 key，留著無害。
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
