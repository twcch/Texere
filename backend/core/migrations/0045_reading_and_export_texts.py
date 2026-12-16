"""補上稿件匯出與閱讀進度文案；只補缺，不覆寫後台自訂內容。"""
from django.core.cache import cache
from django.db import migrations

TEXTS = {'book.export_title': ('稿件匯出：標題', '匯出稿件'),
 'book.export_hint': ('稿件匯出：範圍說明', '下載目前所有章節的稿件，包含草稿；不包含提示詞、角色設定或帳務資料。'),
 'book.export_format': ('稿件匯出：格式欄位', '檔案格式'),
 'book.export_txt': ('稿件匯出：純文字格式', '純文字（TXT）'),
 'book.export_md': ('稿件匯出：Markdown 格式', 'Markdown（MD）'),
 'book.export_download': ('稿件匯出：下載按鈕', '下載稿件'),
 'book.export_busy': ('稿件匯出：處理中', '正在準備下載…'),
 'book.export_failed': ('稿件匯出：下載失敗', '稿件下載失敗，請稍後重試。'),
 'book.export_save_failed': ('稿件匯出：儲存失敗', '尚有修改未儲存，請完成儲存後再下載。'),
 'book.export_generating': ('稿件匯出：章節生成中', '章節正在生成，請完成後再下載稿件。'),
 'book.export_invalid_format': ('稿件匯出：格式錯誤', '請選擇 TXT 或 Markdown 格式。'),
 'book.export_draft': ('稿件匯出：草稿標記', '草稿'),
 'book.export_empty': ('稿件匯出：空白章節', '本章尚無內文。'),
 'reader.resume_title': ('閱讀進度：標題', '閱讀進度'),
 'reader.resume_note': ('閱讀進度：儲存範圍', '閱讀位置只保存在此瀏覽器，閱讀試閱內容不會更新紀錄。'),
 'reader.resume_continue': ('閱讀進度：繼續按鈕', '繼續上次閱讀'),
 'reader.resume_clear': ('閱讀進度：清除按鈕', '清除此書進度'),
 'reader.resume_cleared': ('閱讀進度：清除完成', '已清除此書在這個瀏覽器的閱讀進度。'),
 'reader.resume_unavailable': ('閱讀進度：無法儲存', '此瀏覽器目前無法保存閱讀進度。')}


def seed_texts(apps, schema_editor):
    SiteText = apps.get_model("core", "SiteText")
    for key, (description, text) in TEXTS.items():
        SiteText.objects.using(schema_editor.connection.alias).get_or_create(
            key=key, defaults={"description": description, "text": text},
        )
    cache.delete("core.site_texts")


class Migration(migrations.Migration):
    dependencies = [("core", "0044_alter_siteconfiguration_openrouter_base_url")]
    operations = [migrations.RunPython(seed_texts, migrations.RunPython.noop)]
