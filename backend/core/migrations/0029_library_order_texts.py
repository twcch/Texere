"""「我的書櫃」拖動排序的提示文案。"""
from django.core.cache import cache
from django.db import migrations

TEXTS = {
    "library.drag_hint": (
        "我的書櫃：拖動排序提示（握把的滑鼠提示與下方說明）",
        "拖動左側握把可調整書櫃順序",
    ),
    "library.order_saving": ("我的書櫃：排序儲存中", "儲存中…"),
    "library.order_saved": ("我的書櫃：排序已儲存", "順序已儲存"),
    "library.order_error": (
        "我的書櫃：排序儲存失敗",
        "順序沒有存成功，已還原；請重新整理再試。",
    ),
}


def add_texts(apps, schema_editor):
    """補上這次新增的文案。用 get_or_create：既有的 key 不覆寫。"""
    SiteText = apps.get_model("core", "SiteText")
    for key, (description, text) in TEXTS.items():
        SiteText.objects.get_or_create(
            key=key, defaults={"description": description, "text": text}
        )
    cache.delete("core.site_texts")


def remove_texts(apps, schema_editor):
    """倒退：刪掉這次新增的文案。"""
    apps.get_model("core", "SiteText").objects.filter(key__in=TEXTS).delete()
    cache.delete("core.site_texts")


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0028_chat"),
    ]

    operations = [
        migrations.RunPython(add_texts, remove_texts),
    ]
