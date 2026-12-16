"""新增作品頁的引言改寫：把「全局提示」換成「分類與簡介」。

只換仍停在舊預設值的那一列——營運端已經改過這段字的話，這次遷移不動它。
"""
from django.db import migrations


OLD_DEFAULT = "先立下書名與全局提示；建立作品不扣 credit，之後在工作台逐章生成時才依模型費率計費。"
NEW_DEFAULT = "先立下書名、分類與簡介；建立作品不扣 credit，之後在工作台補上提示並逐章生成時才依模型費率計費。"


def update_default_lede(apps, schema_editor):
    """改寫既有文案的內容。只換仍停在舊預設值的那幾列，營運端改過的不動。"""
    SiteText = apps.get_model("core", "SiteText")
    SiteText.objects.filter(key="newbook.lede", text=OLD_DEFAULT).update(text=NEW_DEFAULT)


def restore_default_lede(apps, schema_editor):
    """倒退：把文案改回這次調整之前的樣子。"""
    SiteText = apps.get_model("core", "SiteText")
    SiteText.objects.filter(key="newbook.lede", text=NEW_DEFAULT).update(text=OLD_DEFAULT)


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(update_default_lede, restore_default_lede),
    ]
