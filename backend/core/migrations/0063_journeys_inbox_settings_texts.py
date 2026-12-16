"""新增文案；只有仍使用內建舊文案的欄位才更新，保留自訂內容。"""
from django.core.cache import cache
from django.db import migrations

TEXTS = {'journey.resume': ('接續任務：區塊', '接著上次的故事'),
 'journey.read': ('接續任務：閱讀', '繼續閱讀'),
 'journey.find': ('接續任務：探索', '找故事'),
 'journey.create': ('接續任務：創作', '開始創作'),
 'inbox.title': ('整合收件匣：標題', '更新與回覆'),
 'inbox.help': ('整合收件匣：說明', '在這裡查看作品更新與收到的互動。通知不包含回覆正文，開啟時會再次檢查權限；查看更新不等於章節已讀。'),
 'inbox.preferences': ('整合收件匣：偏好', '通知來源設定'),
 'inbox.updates': ('整合收件匣：作品更新', '作品更新'),
 'inbox.replies': ('整合收件匣：互動', '章節留言與書評互動'),
 'inbox.comments': ('整合收件匣：章節留言', '章節留言或回覆'),
 'inbox.reviews': ('整合收件匣：書評', '作品收到書評'),
 'inbox.review_replies': ('整合收件匣：書評回覆', '作者回覆了你的書評'),
 'inbox.community': ('整合收件匣：社群', '社群回覆'),
 'inbox.unread': ('整合收件匣：未讀', '尚未查看'),
 'inbox.open': ('整合收件匣：開啟', '查看並標為已讀'),
 'inbox.save': ('整合收件匣：儲存', '儲存通知設定'),
 'inbox.saved': ('整合收件匣：已儲存', '通知來源設定已儲存。'),
 'inbox.empty': ('整合收件匣：空狀態', '目前沒有尚未查看的更新或回覆。'),
 'inbox.limit': ('整合收件匣：範圍', '每個來源顯示最近 20 筆未讀項目；較早記錄可從下方來源頁面查看。關閉來源不會刪除原紀錄。'),
 'inbox.history': ('整合收件匣：歷史', '各來源歷史紀錄'),
 'inbox.busy': ('整合收件匣：忙碌', '目前無法標記，請稍後再試。'),
 'settings.history': ('AI 設定歷史：標題', 'AI 設定變更紀錄'),
 'settings.help': ('AI 設定歷史：說明',
                   '檢查 AI 補完與角色 AI 註記的設定變更，必要時撤回。每個對象保留最近 20 次補完；設定撤回不會退款，也不會改動章節正文或發布版本。'),
 'settings.preview': ('AI 設定歷史：預覽', '補完前後變更'),
 'settings.before': ('AI 設定歷史：前', '補完前'),
 'settings.after': ('AI 設定歷史：後', '補完後'),
 'settings.cost': ('AI 設定歷史：費用（{n}）', '此補完已使用 {n} credits。'),
 'settings.undo': ('AI 設定歷史：撤回', '確認撤回此設定變更'),
 'settings.undo_help': ('AI 設定歷史：撤回說明', '只還原這次補完影響的設定。已完成的 AI 呼叫維持原計費；後續若有其他編輯，系統會阻擋覆蓋。'),
 'settings.unavailable': ('AI 設定歷史：不可撤回', '目前無法撤回：設定已有後續變動、正在生成、對象已移除，或此筆已撤回。'),
 'settings.conflict': ('AI 設定歷史：衝突', '無法撤回：設定已有後續變更、對象正在生成或暫時忙碌。你的目前設定已保留，請重新檢查。'),
 'settings.restored': ('AI 設定歷史：已還原', '已撤回此設定變更；既有正文、發布版本及帳務均保留。'),
 'settings.undone': ('AI 設定歷史：已撤回', '已撤回'),
 'settings.view': ('AI 設定歷史：查看', '查看變更摘要'),
 'settings.no_diff': ('AI 設定歷史：無差異', '此補完沒有改變設定內容，計費仍依實際成功呼叫結算。'),
 'settings.empty_history': ('AI 設定歷史：空狀態', '尚無本次功能上線後的 AI 補完紀錄。既有設定維持原樣。'),
 'settings.back': ('AI 設定歷史：回工作台', '返回創作工作台'),
 'settings.field_global_prompt': ('AI 設定歷史：全局補充內容', '全局補充內容'),
 'settings.field_prompt': ('AI 設定歷史：本章提示', '本章提示'),
 'settings.field_profile': ('AI 設定歷史：補充內容', '補充內容'),
 'settings.field_name': ('AI 設定歷史：名稱', '名稱'),
 'settings.field_summary': ('AI 設定歷史：一句話簡介', '一句話簡介'),
 'settings.field_title': ('AI 設定歷史：章名', '章名'),
 'settings.field_details': ('AI 設定歷史：設定細項', '設定細項'),
 'settings.scope_book': ('AI 設定歷史：全局設定', '全局設定'),
 'settings.scope_chapter': ('AI 設定歷史：本章設定', '本章設定'),
 'settings.scope_character': ('AI 設定歷史：角色設定', '角色設定'),
 'settings.scope_prop': ('AI 設定歷史：物件設定', '物件設定'),
 'inbox.back': ('整合收件匣：返回', '← 返回更新與回覆')}
TEXTS.update({'settings.scope_notes': ('AI 設定歷史：角色註記', '角色 AI 註記'), 'settings.field_ai_notes': ('AI 設定歷史：AI 註記', 'AI 註記')})
UPDATES = {'auth.login_lede': ('回到案頭，接著寫下一章。', '登入後接續閱讀、收藏與創作。'), 'auth.register_lede': ('建立帳號時會一次獲得 {n} credits，之後不會再次發放；立刻開始你的第一部作品。', '建立帳號即可收藏、續讀與創作；首次註冊獲得 {n} credits，之後不會再次發放。'), 'ui.auth_story_title': ('為故事，留一張書桌。', '閱讀新故事，也寫下你的篇章。'), 'ui.auth_story_body': ('收好靈感、展開角色，讓每一次回到案頭，都能接著寫下去。', '收藏喜歡的故事、接續閱讀，也為自己的創作留一個位置。')}


def seed(apps, schema_editor):
    rows = apps.get_model("core", "SiteText").objects.using(schema_editor.connection.alias)
    for key, (description, text) in TEXTS.items():
        rows.get_or_create(key=key, defaults={"description": description, "text": text})
    for key, (old, new) in UPDATES.items():
        rows.filter(key=key, text=old).update(text=new)
    cache.delete("core.site_texts")


class Migration(migrations.Migration):
    dependencies = [("core", "0062_accessible_discovery_texts")]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
