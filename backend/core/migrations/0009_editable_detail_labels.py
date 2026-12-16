"""細項的欄位名改成可自由編輯後，說明文字跟著調整。"""
from django.core.cache import cache
from django.db import migrations


OLD_TEXT = (
    "一行一件事，寫進提示時會轉成「- 欄位: 內容」。留"
    "白的欄位不會送出，要問哪些欄位可在後台的「提示詞預設欄位」調整。"
)
NEW_TEXT = (
    "一行一件事，寫進提示時會轉成「- 欄位: 內容」。欄位名可以改"
    "、可以刪、可以加；留白的欄位不會送出。開新作品時預先擺出哪幾列，可在後台的「提示詞預設欄位」設定。"
)


def update_hint(apps, schema_editor):
    """改寫既有文案的內容。只換仍停在舊預設值的那幾列，營運端改過的不動。"""
    SiteText = apps.get_model("core", "SiteText")
    SiteText.objects.filter(key="studio.details_hint", text=OLD_TEXT).update(text=NEW_TEXT)
    cache.delete("core.site_texts")


def restore_hint(apps, schema_editor):
    """倒退：把文案改回這次調整之前的樣子。"""
    SiteText = apps.get_model("core", "SiteText")
    SiteText.objects.filter(key="studio.details_hint", text=NEW_TEXT).update(text=OLD_TEXT)
    cache.delete("core.site_texts")


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0008_prompt_detail_texts"),
    ]

    operations = [
        migrations.RunPython(update_hint, restore_hint),
    ]
