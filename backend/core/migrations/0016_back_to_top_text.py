"""全站右下角的「回到頂部」按鈕文案。"""
from django.core.cache import cache
from django.db import migrations


def add_text(apps, schema_editor):
    """補上這次新增的文案。用 get_or_create：既有的 key 不覆寫。"""
    SiteText = apps.get_model("core", "SiteText")
    SiteText.objects.get_or_create(
        key="common.back_to_top",
        defaults={
            "description": "全站：回到頂部按鈕（滑鼠提示與朗讀）",
            "text": "回到頂部",
        },
    )
    cache.delete("core.site_texts")


def remove_text(apps, schema_editor):
    """倒退：刪掉這次新增的文案。"""
    SiteText = apps.get_model("core", "SiteText")
    SiteText.objects.filter(key="common.back_to_top").delete()
    cache.delete("core.site_texts")


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0015_toc_collapse_texts"),
    ]

    operations = [
        migrations.RunPython(add_text, remove_text),
    ]
