"""唯一的一章也能刪：補上專屬的確認文案，拿掉「至少要保留一章」的錯誤訊息。"""
from django.core.cache import cache
from django.db import migrations

ADDED = {
    "dialog.delete_body_last": (
        "刪除章節對話框：內文（唯一的一章，{chapter}／{title} 為章次章名）",
        "{chapter}〈{title}〉與其內文會被永久刪除，無法復原。這是這本小說唯一的一章，"
        "刪除後會留下一章空白的第一章讓你重新開始。",
    ),
}

REMOVED = ("errors.only_chapter",)


def apply_texts(apps, schema_editor):
    """補上這次新增的文案。用 get_or_create：既有的 key 不覆寫。"""
    SiteText = apps.get_model("core", "SiteText")
    for key, (description, text) in ADDED.items():
        SiteText.objects.get_or_create(
            key=key, defaults={"description": description, "text": text}
        )
    SiteText.objects.filter(key__in=REMOVED).delete()
    cache.delete("core.site_texts")


def revert_texts(apps, schema_editor):
    """倒退：刪掉這次新增的文案。"""
    SiteText = apps.get_model("core", "SiteText")
    SiteText.objects.filter(key__in=ADDED).delete()
    SiteText.objects.get_or_create(
        key="errors.only_chapter",
        defaults={"description": "刪除章節：只剩一章", "text": "至少要保留一章。"},
    )
    cache.delete("core.site_texts")


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0030_character_ai_notes"),
    ]

    operations = [
        migrations.RunPython(apply_texts, revert_texts),
    ]
