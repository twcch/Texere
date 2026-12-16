"""複製小說本的入口、確認與錯誤文案。"""
from django.core.cache import cache
from django.db import migrations

TEXTS = {
    "book.duplicate": ("複製小說本：入口與對話框標題", "複製小說本"),
    "book.duplicate_body": (
        "複製小說本：確認說明（{title} 為原書名）",
        "將《{title}》複製為《{title}（副本）》，包含全局設定、全部章節與內文、提示詞、角色及物件設定。"
        "副本會設為私人作品，完成後直接開啟副本。",
    ),
    "book.duplicate_confirm": ("複製小說本：確認按鈕", "建立副本"),
    "book.duplicate_busy": ("複製小說本：處理中按鈕", "正在建立副本…"),
    "book.duplicate_error": ("複製小說本：失敗提示", "小說本未能複製，請稍後再試。"),
    "book.duplicate_save_error": (
        "複製小說本：尚有未儲存變更",
        "仍有變更未能儲存，尚未建立副本。請確認欄位內容與網路連線後再試。",
    ),
    "book.duplicate_generating": (
        "複製小說本：仍在生成或補完",
        "這本小說仍有內容正在生成或補完，請完成後再複製。",
    ),
}


def add_texts(apps, schema_editor):
    SiteText = apps.get_model("core", "SiteText")
    for key, (description, text) in TEXTS.items():
        SiteText.objects.get_or_create(
            key=key, defaults={"description": description, "text": text}
        )
    cache.delete("core.site_texts")


def remove_texts(apps, schema_editor):
    apps.get_model("core", "SiteText").objects.filter(key__in=TEXTS).delete()
    cache.delete("core.site_texts")


class Migration(migrations.Migration):
    dependencies = [("core", "0032_chat_book_texts")]
    operations = [migrations.RunPython(add_texts, remove_texts)]
