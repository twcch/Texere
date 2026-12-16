"""「AI 補完提示」改成先問指示、再依序填欄位，需要的對話框文案。"""
from django.core.cache import cache
from django.db import migrations


TEXTS = {
    "dialog.ai_fill_title": (
        "AI 補完對話框：標題",
        "AI 補完提示",
    ),
    "dialog.ai_fill_body": (
        "AI 補完對話框：說明",
        "寫下你想要的方向，AI 會把內容依序填進目前的每一個欄位——不會新增欄位，放不進欄位的資訊一律寫到「補充內容」。已經填好的內容會保留，只往上補。",
    ),
    "dialog.ai_fill_placeholder": (
        "AI 補完對話框：輸入框提示文字",
        "例如：三十歲的女性上班族，外冷內熱，講話簡短，家裡有個生病的母親。",
    ),
    "dialog.ai_fill_confirm": (
        "AI 補完對話框：確定按鈕（{cost} 為費用）",
        "開始補完 · −{cost} credits",
    ),
    "dialog.ai_fill_confirm_free": (
        "AI 補完對話框：確定按鈕（本次費用為零）",
        "開始補完",
    ),
    "dialog.ai_fill_empty": (
        "AI 補完對話框：一個欄位都沒有時",
        "目前一個欄位都沒有——先按「＋ 新增一列」加幾個欄位。",
    ),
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
        ("core", "0010_character_chapter_texts"),
    ]

    operations = [
        migrations.RunPython(add_texts, remove_texts),
    ]
