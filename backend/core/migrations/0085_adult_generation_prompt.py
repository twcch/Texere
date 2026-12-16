"""新增 18 禁作品專用的章節生成 system 提示詞，保留既有後台自訂值。"""
from django.core.cache import cache
from django.db import migrations


def seed(apps, schema_editor):
    from core.prompt_defaults import CHAPTER_GENERATE_ADULT, DEFAULT_SYSTEM_PROMPTS

    alias = schema_editor.connection.alias
    prompts = apps.get_model("core", "SystemPrompt").objects.using(alias)
    name, description, text = DEFAULT_SYSTEM_PROMPTS[CHAPTER_GENERATE_ADULT]
    # 與「章節生成」同一個排序值：清單依 (sort_order, key) 排，自然緊接在它後面；
    # 下一次 bootstrap 的 sync_defaults 會再依程式宣告順序重編號。
    prompts.get_or_create(
        key=CHAPTER_GENERATE_ADULT,
        defaults={"name": name, "description": description, "text": text, "sort_order": 1},
    )
    cache.delete("core.system_prompts")


class Migration(migrations.Migration):
    dependencies = [("core", "0084_remove_unused_texts")]
    # 倒退時保留這一列：可能已被營運端改寫，舊版程式不讀這個 key，留著無害。
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
