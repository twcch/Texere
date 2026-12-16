"""補上閱讀設定、探索與建立草稿文案，保留既有自訂值。"""
from django.core.cache import cache
from django.db import migrations

TEXTS = {'history.records_range': ('紀錄列表：目前範圍（{start}、{end}、{total}）', '第 {start}–{end} 筆，共 {total} 筆'),
 'history.pagination': ('紀錄列表：分頁導航', '紀錄列表分頁'),
 'reader.back_reading_library': ('閱讀：返回閱讀書櫃', '← 返回閱讀書櫃'),
 'catalog.chapter_price': ('作品卡：付費章節售價（{n}）', '{n} 金幣／付費章'),
 'discovery.filters_title': ('探索：篩選收合標題', '篩選與排序'),
 'discovery.remove_filter': ('探索：移除單一篩選（{label}）', '移除「{label}」篩選'),
 'reader.settings_title': ('閱讀：設定標題', '閱讀設定'),
 'reader.settings_font_size': ('閱讀：字級標籤', '字級'),
 'reader.settings_font': ('閱讀：字體標籤', '字體'),
 'reader.settings_font_serif': ('閱讀：明體選項', '明體'),
 'reader.settings_font_sans': ('閱讀：黑體選項', '黑體'),
 'reader.settings_line_height': ('閱讀：行距標籤', '行距'),
 'reader.settings_line_compact': ('閱讀：緊湊行距', '緊湊'),
 'reader.settings_line_comfortable': ('閱讀：舒適行距', '舒適'),
 'reader.settings_line_spacious': ('閱讀：寬鬆行距', '寬鬆'),
 'reader.settings_width': ('閱讀：行寬標籤', '行寬'),
 'reader.settings_width_standard': ('閱讀：標準行寬', '標準'),
 'reader.settings_width_focused': ('閱讀：集中行寬', '集中'),
 'reader.settings_width_wide': ('閱讀：寬版行寬', '寬版'),
 'reader.settings_reset': ('閱讀：重設偏好', '恢復預設'),
 'reader.settings_note': ('閱讀：偏好保存說明', '閱讀偏好會記在這個瀏覽器，切換章節也會保留。'),
 'reader.jump_label': ('閱讀：章節跳轉標籤', '跳至章節'),
 'reader.jump_go': ('閱讀：章節跳轉按鈕', '前往'),
 'ui.newbook_draft_available': ('新增作品：草稿提示', '這個分頁有尚未建立的草稿。'),
 'ui.newbook_draft_restore': ('新增作品：恢復草稿', '接續草稿'),
 'ui.newbook_draft_discard': ('新增作品：捨棄草稿', '捨棄草稿'),
 'ui.newbook_draft_saved': ('新增作品：暫存成功', '草稿已暫存於這個分頁，可在重新整理後接續。'),
 'ui.newbook_draft_unavailable': ('新增作品：無法暫存', '瀏覽器無法暫存草稿，離開前請先備份內容。'),
 'ui.newbook_draft_restored': ('新增作品：恢復完成', '已接續草稿，確認內容後即可建立作品。'),
 'ui.newbook_creating': ('新增作品：提交中', '建立中…'),
 'ui.newbook_preview_title': ('新增作品：預覽標題', '作品預覽'),
 'ui.newbook_preview_empty': ('新增作品：預覽空白書名', '你的故事書名'),
 'ui.newbook_blurb_count': ('新增作品：簡介字數（{n}）', '{n} 字')}


def seed_texts(apps, schema_editor):
    rows = apps.get_model("core", "SiteText").objects.using(schema_editor.connection.alias)
    for key, (description, text) in TEXTS.items():
        rows.get_or_create(key=key, defaults={"description": description, "text": text})
    # 只更新仍為舊預設的範圍說明，管理員已編輯的文字保留。
    rows.filter(key="coin.orders_note", text="列出最近 10 筆現金付款訂單，包含金幣儲值與先前的禮包付款。").update(
        text="列出現金付款訂單，包含金幣儲值與先前的禮包付款；每頁 10 筆，可翻頁查看較早的紀錄。",
        description="付款：訂單範圍",
    )
    rows.filter(key="shop.orders_note", text="列出最近 50 筆兌換訂單。").update(
        text="每頁顯示 50 筆兌換訂單，可翻頁查看較早的紀錄。",
    )
    cache.delete("core.site_texts")


class Migration(migrations.Migration):
    dependencies = [("core", "0050_platform_ui_texts")]
    operations = [migrations.RunPython(seed_texts, migrations.RunPython.noop)]
