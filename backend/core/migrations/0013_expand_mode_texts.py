"""重新生成對話框加入「延伸加長」模式，需要的文案。"""
from django.core.cache import cache
from django.db import migrations


TEXTS = {
    "dialog.regen_mode_rewrite": (
        "重新生成對話框：模式－重寫本章",
        "重寫本章",
    ),
    "dialog.regen_mode_expand": (
        "重新生成對話框：模式－延伸加長",
        "延伸加長",
    ),
    "dialog.regen_expand_hint": (
        "重新生成對話框：延伸加長說明（{n} 為目標字數）",
        "保留現有的劇情、對白與結尾，只補寫細節與描寫，把整章拉長到至少 {n} 字。想特別加強哪裡，寫在下面。",
    ),
    "errors.expand_empty": (
        "延伸加長：沒有內文",
        "這一章還沒有內文，沒有東西可以延伸。",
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
        ("core", "0012_reorder_and_book_delete_texts"),
    ]

    operations = [
        migrations.RunPython(add_texts, remove_texts),
    ]
