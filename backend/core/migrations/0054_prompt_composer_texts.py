"""新增 AI 補完編輯器文案，保留後台既有自訂內容。"""
from django.core.cache import cache
from django.db import migrations

TEXTS = {'dialog.ai_fill_summary': ('AI 補完：簡短說明', '寫下這次想補充的構想或要求，AI 會連同現有設定一起整理。留白也可以直接補完。'),
 'dialog.ai_fill_reload': ('AI 補完：成功後畫面恢復提示', '補完已完成並儲存，但畫面未能更新。請重新整理讀取結果，無須再次補完。'),
 'dialog.ai_fill_help_toggle': ('AI 補完：展開說明', 'AI 會如何整理設定？'),
 'dialog.ai_fill_input_label': ('AI 補完：輸入標籤', '這次的構想與要求'),
 'dialog.ai_fill_input_help': ('AI 補完：輸入說明', '可分段描述情節、人物動機、語氣，以及希望保留或避免的內容。'),
 'dialog.ai_fill_long_placeholder': ('AI 補完：長文輸入提示', '想補充的情節或設定…\n\n希望保留的內容…\n\n希望避免的走向…'),
 'dialog.ai_fill_draft_tab': ('AI 補完：草稿保存範圍', '草稿只暫存於此瀏覽器分頁，送出前不會寫入作品設定。'),
 'dialog.ai_fill_save_close': ('AI 補完：保留並關閉', '保留草稿並關閉'),
 'dialog.ai_fill_close': ('AI 補完：關閉按鈕標籤', '關閉並保留草稿'),
 'dialog.ai_fill_focus_expand': ('AI 補完：專注模式按鈕', '專注編輯'),
 'dialog.ai_fill_focus_restore': ('AI 補完：退出專注模式', '返回一般檢視'),
 'dialog.ai_fill_count': ('AI 補完：字數（{count}、{limit}）', '{count} / {limit} 字'),
 'dialog.ai_fill_draft_saved': ('AI 補完：草稿暫存成功', '草稿已暫存於此分頁'),
 'dialog.ai_fill_draft_restored': ('AI 補完：恢復草稿', '已接續此對象的草稿'),
 'dialog.ai_fill_draft_memory': ('AI 補完：瀏覽器無法暫存', '目前只能在本頁保留，重新整理前請先複製備份。'),
 'dialog.ai_fill_draft_empty': ('AI 補完：空白草稿', '可留白，讓 AI 依現有設定構思'),
 'dialog.ai_fill_too_long': ('AI 補完：超過字數上限（{limit}）', '補完要求最多 {limit} 字，請精簡後再送出；輸入內容仍會保留。'),
 'dialog.ai_fill_busy': ('AI 補完：處理中提示', 'AI 正在整理設定，請稍候。草稿會保留到補完成功。'),
 'dialog.ai_fill_cost': ('AI 補完：費用說明', '補完會使用所選模型並消耗 credit，依實際產出計費。'),
 'dialog.ai_fill_target_global': ('AI 補完：全局對象（{title}）', '全局設定 · {title}'),
 'dialog.ai_fill_target_chapter': ('AI 補完：章節對象（{number}、{title}）', '{number} · {title}'),
 'dialog.ai_fill_target_character': ('AI 補完：角色對象（{name}）', '角色設定 · {name}'),
 'dialog.ai_fill_target_prop': ('AI 補完：物件對象（{name}）', '物件設定 · {name}')}


def seed_texts(apps, schema_editor):
    rows = apps.get_model("core", "SiteText").objects.using(schema_editor.connection.alias)
    for key, (description, text) in TEXTS.items():
        rows.get_or_create(key=key, defaults={"description": description, "text": text})
    cache.delete("core.site_texts")


class Migration(migrations.Migration):
    dependencies = [("core", "0053_seo_publication_texts")]
    operations = [migrations.RunPython(seed_texts, migrations.RunPython.noop)]
