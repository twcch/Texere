"""章節目錄可收合，需要的按鈕文案。"""
from django.core.cache import cache
from django.db import migrations


TEXTS = {
    "reader.toc_collapse": ("閱讀目錄：收合按鈕（滑鼠提示）", "收合目錄"),
    "reader.toc_expand": ("閱讀目錄：展開按鈕（滑鼠提示）", "展開目錄"),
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
        ("core", "0014_reader_toc_text"),
    ]

    operations = [
        migrations.RunPython(add_texts, remove_texts),
    ]
