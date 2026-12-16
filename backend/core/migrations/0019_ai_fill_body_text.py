"""補完的欄位改由 AI 自行決定，對話框說明跟著調整。

只改仍是舊預設值的那一列，後台自行改過的不動。
"""
from django.core.cache import cache
from django.db import migrations


OLD_TEXT = (
    "寫下你想要的方向，AI 會把內容依序填進目前的每一個欄位——不會新增欄"
    "位，放不進欄位的資訊一律寫到「補充內容」。已經填好的內容會保留，只往上補。"
)
NEW_TEXT = (
    "寫下你想要的方向。目前的欄位只是給 AI 參考——它會依這一筆的需要決定留哪些、"
    "改名、合併或多加幾個，不適合切成欄位的就寫到「補充內容」。你已經寫下的內容不會弄"
    "丟，但可能被改寫得更清楚或換個欄位放。"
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
        ("core", "0018_invite_texts"),
    ]

    operations = [
        migrations.RunPython(update_text, restore_text),
    ]
