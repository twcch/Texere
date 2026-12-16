"""角色可以指定出現在哪幾章，需要的文案。"""
from django.core.cache import cache
from django.db import migrations


TEXTS = {
    "studio.character_chapters": (
        "工作台：角色出現的章節欄位",
        "出現的章節",
    ),
    "studio.character_chapters_hint": (
        "工作台：角色出現的章節說明",
        "只有勾選的章節會把這個角色的設定帶進提示。一章都沒勾表示全書都在。主角每一章都會帶，不必勾選。",
    ),
    "studio.character_chapters_empty": (
        "工作台：還沒有章節時的說明",
        "還沒有章節——先在「內文撰寫」新增一章。",
    ),
}


def add_texts(apps, schema_editor):
    """補上這次新增的文案。用 get_or_create：既有的 key 不覆寫。"""
    SiteText = apps.get_model("core", "SiteText")
    for key, (description, text) in TEXTS.items():
        SiteText.objects.get_or_create(
            key=key, defaults={"description": description, "text": text},
        )
    cache.delete("core.site_texts")


def remove_texts(apps, schema_editor):
    """倒退：刪掉這次新增的文案。"""
    SiteText = apps.get_model("core", "SiteText")
    SiteText.objects.filter(key__in=TEXTS).delete()
    cache.delete("core.site_texts")


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0009_editable_detail_labels"),
    ]

    operations = [
        migrations.RunPython(add_texts, remove_texts),
    ]
