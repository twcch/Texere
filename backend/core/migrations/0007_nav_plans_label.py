"""導覽列的「贊助禮包」改稱「贊助方案」。

只改仍是舊預設值的那一列；後台已經自行改過文字的不動。
"""
from django.core.cache import cache
from django.db import migrations


OLD_TEXT = "贊助禮包"
NEW_TEXT = "贊助方案"
OLD_DESCRIPTION = "導覽列：贊助禮包"
NEW_DESCRIPTION = "導覽列：贊助方案"


def rename_nav_label(apps, schema_editor):
    """改寫既有文案的內容。只換仍停在舊預設值的那幾列，營運端改過的不動。"""
    SiteText = apps.get_model("core", "SiteText")
    SiteText.objects.filter(key="nav.plans", text=OLD_TEXT).update(text=NEW_TEXT)
    SiteText.objects.filter(key="nav.plans").update(description=NEW_DESCRIPTION)
    cache.delete("core.site_texts")


def restore_nav_label(apps, schema_editor):
    """倒退：把文案改回這次調整之前的樣子。"""
    SiteText = apps.get_model("core", "SiteText")
    SiteText.objects.filter(key="nav.plans", text=NEW_TEXT).update(text=OLD_TEXT)
    SiteText.objects.filter(key="nav.plans").update(description=OLD_DESCRIPTION)
    cache.delete("core.site_texts")


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0006_remove_memory_feature"),
    ]

    operations = [
        migrations.RunPython(rename_nav_label, restore_nav_label),
    ]
