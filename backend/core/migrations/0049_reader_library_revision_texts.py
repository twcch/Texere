"""補上探索、讀者書櫃、同步、版本與 Word 文案，保留管理員自訂內容。"""
from django.core.cache import cache
from django.db import migrations

TEXTS = {'book.export_docx': ('稿件匯出：Word 格式', 'Word（DOCX）'),
 'discovery.state': ('作品探索：完稿狀態', '作品狀態'),
 'discovery.all_states': ('作品探索：所有狀態', '所有狀態'),
 'discovery.price': ('作品探索：付費篩選', '閱讀費用'),
 'discovery.all_prices': ('作品探索：所有費用', '不限費用'),
 'discovery.free': ('作品探索：免費作品', '全書免費'),
 'discovery.paid': ('作品探索：包含付費章節', '含付費章節'),
 'discovery.sort': ('作品探索：排序', '排序方式'),
 'discovery.updated': ('作品探索：更新排序', '最近更新'),
 'discovery.newest': ('作品探索：建立排序', '最新作品'),
 'discovery.length': ('作品探索：字數排序', '字數最多'),
 'discovery.apply': ('作品探索：套用篩選', '套用篩選'),
 'discovery.search_help': ('作品探索：搜尋範圍', '搜尋書名、簡介或作者，搭配篩選找到下一部作品。'),
 'discovery.pagination': ('作品探索：分頁導航', '作品列表分頁'),
 'discovery.previous': ('作品探索：上一頁', '上一頁'),
 'discovery.next': ('作品探索：下一頁', '下一頁'),
 'discovery.page_label': ('作品探索：頁數連結（{n}）', '第 {n} 頁'),
 'revision.open': ('章節版本：開啟按鈕', '版本紀錄'),
 'revision.title': ('章節版本：標題', '章節版本紀錄'),
 'revision.help': ('章節版本：保存範圍', '自動保留最近 50 個不同的正文版本；還原前也會保存目前稿件。'),
 'revision.loading': ('章節版本：讀取中', '正在讀取版本…'),
 'revision.empty': ('章節版本：空白狀態', '尚無正文版本。開始撰寫或生成後會自動保存。'),
 'revision.preview': ('章節版本：預覽標題', '版本預覽'),
 'revision.select': ('章節版本：選擇提示', '選擇版本以查看正文'),
 'revision.confirm_label': ('章節版本：還原確認', '我已確認預覽，要以這個版本取代目前章名與正文。'),
 'revision.restore': ('章節版本：還原按鈕', '還原這個版本'),
 'revision.restoring': ('章節版本：還原中', '正在還原…'),
 'revision.close': ('章節版本：關閉按鈕', '關閉版本紀錄'),
 'revision.manual': ('章節版本：人工來源', '人工編輯'),
 'revision.ai': ('章節版本：生成來源', 'AI 生成'),
 'revision.ai_partial': ('章節版本：部分生成來源', 'AI 保留片段'),
 'revision.restore_source': ('章節版本：還原來源', '還原前後'),
 'revision.conflict': ('章節版本：內容衝突', '章節已在另一個分頁更新，請重新讀取版本後再確認。'),
 'revision.failed': ('章節版本：寫入失敗', '版本紀錄暫時無法儲存，原稿已保留。請稍後重試。'),
 'revision.load_failed': ('章節版本：讀取失敗', '無法讀取版本紀錄，請稍後重試。'),
 'revision.save_failed': ('章節版本：編輯未儲存', '目前編輯尚未儲存，請先重試儲存再操作版本。'),
 'revision.busy': ('章節版本：生成中', '章節正在生成，完成後才能還原版本。'),
 'reader_library.title': ('讀者書櫃：標題', '閱讀書櫃'),
 'reader_library.kicker': ('讀者書櫃：小標', 'YOUR READING DESK'),
 'reader_library.lede': ('讀者書櫃：說明', '收藏想讀的作品，換一部裝置也能接著讀。'),
 'reader_library.discover': ('讀者書櫃：探索入口', '探索公開作品'),
 'reader_library.tabs': ('讀者書櫃：分類導覽', '閱讀書櫃分類'),
 'reader_library.bookmarks_tab': ('讀者書櫃：收藏分類', '我的收藏'),
 'reader_library.recent_tab': ('讀者書櫃：最近閱讀分類', '最近閱讀'),
 'reader_library.add_bookmark': ('讀者書櫃：收藏按鈕', '收藏作品'),
 'reader_library.remove_bookmark': ('讀者書櫃：取消按鈕', '取消收藏'),
 'reader_library.remove_named': ('讀者書櫃：取消收藏標籤（{title}）', '取消收藏《{title}》'),
 'reader_library.save_login': ('讀者書櫃：登入提示', '登入後收藏'),
 'reader_library.bookmarked': ('讀者書櫃：收藏成功', '已加入閱讀書櫃。'),
 'reader_library.unbookmarked': ('讀者書櫃：取消成功', '已取消收藏。'),
 'reader_library.start_reading': ('讀者書櫃：閱讀入口', '開始閱讀'),
 'reader_library.chapter_progress': ('讀者書櫃：章節位置（{n}）', '本章閱讀位置 {n}%'),
 'reader_library.bookmarks_empty': ('讀者書櫃：收藏空白標題', '把想讀的故事，留在這裡。'),
 'reader_library.bookmarks_empty_body': ('讀者書櫃：收藏空白說明', '在作品閱讀頁點選「收藏作品」，就能加入你的閱讀書櫃。'),
 'reader_library.recent_empty': ('讀者書櫃：最近閱讀空白標題', '還沒有閱讀紀錄'),
 'reader_library.recent_empty_body': ('讀者書櫃：最近閱讀空白說明', '登入後閱讀並捲動正文，這裡會留下可跨裝置繼續的章節。'),
 'reader_library.sync_note': ('會員續讀：說明', '閱讀位置會同步到會員帳號。只有實際閱讀時才更新；試閱不會覆寫完整進度。'),
 'reader_library.sync_loading': ('會員續讀：讀取中', '正在讀取會員閱讀位置…'),
 'reader_library.sync_saving': ('會員續讀：同步中', '正在同步閱讀位置…'),
 'reader_library.sync_saved': ('會員續讀：同步完成', '閱讀位置已同步。'),
 'reader_library.sync_failed': ('會員續讀：同步失敗', '暫時無法同步；你仍可在這個瀏覽器繼續閱讀。'),
 'reader_library.sync_local': ('會員續讀：本機未同步', '這個瀏覽器的閱讀變更尚未同步。'),
 'reader_library.sync_cleared': ('會員續讀：清除同步完成', '已清除此作品在會員帳號中的閱讀位置。'),
 'reader_library.login_required': ('會員續讀：需要登入', '請先登入，再使用會員閱讀進度。'),
 'reader_library.invalid_bookmark': ('讀者書櫃：錯誤收藏狀態', '請選擇明確的收藏狀態。'),
 'reader_library.invalid_progress': ('會員續讀：錯誤進度', '閱讀位置格式不正確，請重新操作。'),
 'reader_library.progress_locked': ('會員續讀：試閱無法同步', '完成章節購買後，才能保存完整閱讀位置。'),
 'reader_library.method_not_allowed': ('會員續讀：錯誤操作', '此閱讀進度操作不支援這個 HTTP 方法。')}


def seed_texts(apps, schema_editor):
    SiteText = apps.get_model("core", "SiteText")
    queryset = SiteText.objects.using(schema_editor.connection.alias)
    for key, (description, text) in TEXTS.items():
        queryset.get_or_create(key=key, defaults={"description": description, "text": text})
    # 只有尚未自訂的舊格式提示才更新，管理員自訂訊息保留。
    queryset.filter(key="book.export_invalid_format", text="請選擇 TXT 或 Markdown 格式。").update(
        text="請選擇 TXT、Markdown 或 Word 格式。",
    )
    cache.delete("core.site_texts")


class Migration(migrations.Migration):
    dependencies = [("core", "0048_ui_upgrade_texts")]
    operations = [migrations.RunPython(seed_texts, migrations.RunPython.noop)]
