"""角色 AI 進程註記的工作台文案與獨立系統提示詞。"""
from django.core.cache import cache
from django.db import migrations


TEXTS = {
    "studio.character_ai_notes": (
        "工作台：角色 AI 註記欄位",
        "AI 註記",
    ),
    "studio.character_ai_notes_hint": (
        "工作台：角色 AI 註記說明",
        "每次成功生成章節後，AI 會評估並補記角色在故事中的變化；"
        "你也可以隨時編修。AI 補完提示不會更動這裡。",
    ),
    "studio.character_ai_notes_ph": (
        "工作台：角色 AI 註記提示文字",
        "角色隨劇情發生的狀態、關係、認知或目標變化…",
    ),
    "studio.character_ai_notes_updating": (
        "工作台：正在更新角色 AI 註記",
        "正在依本章內容更新角色 AI 註記…",
    ),
    "studio.character_ai_notes_warning": (
        "工作台：角色 AI 註記更新失敗",
        "章節已生成，但角色 AI 註記未能更新；你可以直接手動補記。",
    ),
}


def seed(apps, schema_editor):
    """補上角色 AI 註記需要的文案，並同步系統提示詞。

    提示詞與 SystemPrompt.sync_defaults() 同一原則：新 key 補上，
    既有那幾則的名稱／說明／排序跟著程式碼刷新，但 text 永遠不覆寫。
    """
    SiteText = apps.get_model("core", "SiteText")
    for key, (description, text) in TEXTS.items():
        SiteText.objects.get_or_create(
            key=key,
            defaults={"description": description, "text": text},
        )

    # 與 SystemPrompt.sync_defaults 同一原則：新 key 要補上；已存在提示的
    # 名稱／說明／排序跟著程式，但營運編過的 text 永遠不覆寫。
    from core.prompt_defaults import DEFAULT_SYSTEM_PROMPTS

    SystemPrompt = apps.get_model("core", "SystemPrompt")
    for order, (key, (name, description, text)) in enumerate(
        DEFAULT_SYSTEM_PROMPTS.items(), start=1,
    ):
        prompt, created = SystemPrompt.objects.get_or_create(
            key=key,
            defaults={
                "name": name,
                "description": description,
                "text": text,
                "sort_order": order,
            },
        )
        if not created:
            SystemPrompt.objects.filter(pk=prompt.pk).update(
                name=name,
                description=description,
                sort_order=order,
            )
    cache.delete("core.site_texts")
    cache.delete("core.system_prompts")


def unseed(apps, schema_editor):
    """倒退：刪掉這次新增的文案與那一則系統提示詞。"""
    from core.prompt_defaults import CHARACTER_AI_NOTES

    apps.get_model("core", "SiteText").objects.filter(key__in=TEXTS).delete()
    apps.get_model("core", "SystemPrompt").objects.filter(key=CHARACTER_AI_NOTES).delete()
    cache.delete("core.site_texts")
    cache.delete("core.system_prompts")


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0029_library_order_texts"),
    ]

    operations = [
        migrations.RunPython(seed, unseed),
    ]
