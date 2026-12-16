"""章節可拖動排序並隨時刪除、新增「刪除小說本」，文案跟著調整。

「只能刪除最後一章」的錯誤訊息已無對應行為，直接移除；
刪章對話框只改仍是舊預設值的那一列。
"""
from django.core.cache import cache
from django.db import migrations


NEW_TEXTS = {
    "errors.invalid_order": (
        "調整順序：清單對不上",
        "順序與現有清單對不上，請重新整理頁面後再試。",
    ),
    "studio.delete_book": ("工作台：刪除小說本按鈕", "刪除小說本"),
    "studio.delete_book_hint": (
        "工作台：刪除小說本說明",
        "整本作品與所有章節、角色設定會被永久刪除，無法復原。",
    ),
    "studio.drag_hint": ("工作台：拖動排序提示（滑鼠提示）", "拖動可調整順序"),
    "dialog.book_delete_title": ("刪除小說本對話框：標題", "刪除這本小說？"),
    "dialog.book_delete_body": (
        "刪除小說本對話框：內文（{title} 為書名）",
        "《{title}》與其所有章節內文、角色設定會被永久刪除，無法復原。",
    ),
    "dialog.book_delete_confirm": ("刪除小說本對話框：確定按鈕", "確定刪除整本"),
}

OLD_DELETE_BODY = (
    "{chapter}〈{title}〉與其內文會被永久刪除，無法復原。"
    "為了不讓章序斷裂，只能從最後一章一章一章往前刪。"
)
NEW_DELETE_BODY = (
    "{chapter}〈{title}〉與其內文會被永久刪除，無法復原。之後的章節會自動往前遞補章次。"
)


def apply_texts(apps, schema_editor):
    """套用這次的文案調整；已經存在的 key 不覆寫，後台編過的內容一個字都不動。"""
    SiteText = apps.get_model("core", "SiteText")
    for key, (description, text) in NEW_TEXTS.items():
        SiteText.objects.get_or_create(
            key=key, defaults={"description": description, "text": text},
        )
    SiteText.objects.filter(key="dialog.delete_body", text=OLD_DELETE_BODY).update(
        text=NEW_DELETE_BODY,
    )
    SiteText.objects.filter(key="errors.not_last_chapter").delete()
    cache.delete("core.site_texts")


def revert_texts(apps, schema_editor):
    """倒退：刪掉這次新增的文案。"""
    SiteText = apps.get_model("core", "SiteText")
    SiteText.objects.filter(key__in=NEW_TEXTS).delete()
    SiteText.objects.filter(key="dialog.delete_body", text=NEW_DELETE_BODY).update(
        text=OLD_DELETE_BODY,
    )
    SiteText.objects.get_or_create(
        key="errors.not_last_chapter",
        defaults={"description": "刪除章節：不是最後一章", "text": "只能刪除最後一章。"},
    )
    cache.delete("core.site_texts")


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0011_ai_fill_dialog_texts"),
    ]

    operations = [
        migrations.RunPython(apply_texts, revert_texts),
    ]
