"""補完對話框：說明「可以留白，AI 會自己構思」。"""
from django.core.cache import cache
from django.db import migrations


OLD_TEXT = (
    "寫下你想要的方向。目前的欄位只是給 AI 參考——它會依這一筆的需要決定留哪些、"
    "改名、合併或多加幾個，不適合切成欄位的就寫到「補充內容」。你已經寫下的內容不會弄"
    "丟，但可能被改寫得更清楚或換個欄位放。"
)
NEW_TEXT = (
    "可以留白直接送出——什麼都沒寫時，AI 會依已設定的角色與前後章節，自己判斷該往"
    "哪裡走並構思一份出來；章名還是「未命名」的話也會順便取名。想指定方向就寫在下面。"
    "目前的欄位只是給 AI 參考，它會依需要留、改名、合併或多加幾個，不適合切成欄位"
    "的寫到「補充內容」。你已經寫下的內容不會弄丟。"
)


def update_text(apps, schema_editor):
    """改寫既有文案的內容。只換仍停在舊預設值的那幾列，營運端改過的不動。"""
    SiteText = apps.get_model("core", "SiteText")
    SiteText.objects.filter(key="dialog.ai_fill_body", text=OLD_TEXT).update(text=NEW_TEXT)
    cache.delete("core.site_texts")


def restore_text(apps, schema_editor):
    """倒退：把文案改回這次調整之前的樣子。"""
    SiteText = apps.get_model("core", "SiteText")
    SiteText.objects.filter(key="dialog.ai_fill_body", text=NEW_TEXT).update(text=OLD_TEXT)
    cache.delete("core.site_texts")


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0019_ai_fill_body_text"),
    ]

    operations = [
        migrations.RunPython(update_text, restore_text),
    ]
