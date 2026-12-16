"""閱讀器與瀏覽全文加上章節目錄，需要的文案。"""
from django.core.cache import cache
from django.db import migrations


def add_text(apps, schema_editor):
    """補上這次新增的文案。用 get_or_create：既有的 key 不覆寫。"""
    SiteText = apps.get_model("core", "SiteText")
    SiteText.objects.get_or_create(
        key="reader.toc_title",
        defaults={
            "description": "閱讀目錄：左欄標題（閱讀器與瀏覽全文共用）",
            "text": "目錄",
        },
    )
    cache.delete("core.site_texts")


def remove_text(apps, schema_editor):
    """倒退：刪掉這次新增的文案。"""
    SiteText = apps.get_model("core", "SiteText")
    SiteText.objects.filter(key="reader.toc_title").delete()
    cache.delete("core.site_texts")


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0013_expand_mode_texts"),
    ]

    operations = [
        migrations.RunPython(add_text, remove_text),
    ]
