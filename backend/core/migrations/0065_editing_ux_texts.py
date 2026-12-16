"""新增編輯體驗文案；只補缺少的鍵，並只替換仍為舊預設的方向性說明，保留後台自訂文字。"""
from django.core.cache import cache
from django.db import migrations

TEXTS = {'editing.char_count': ('編輯輔助：字數計數（{n} 已用、{max} 上限）', '{n} / {max} 字'),
 'editing.char_near': ('編輯輔助：接近上限的播報（{left} 剩餘）', '剩下 {left} 字可輸入。'),
 'editing.char_over': ('編輯輔助：超過上限的播報（{max}）', '已超過 {max} 字上限，請刪減後再送出；原文已保留。'),
 'editing.char_within': ('編輯輔助：回到上限內的播報', '字數已回到上限內。'),
 'studio.content_editor_label': ('工作台：正文編輯器名稱', '章節正文'),
 'studio.content_dblclick_hint': ('工作台：雙擊段落編輯提示', '雙擊任一段落，就能從那裡開始編輯。'),
 'studio.content_word_count': ('工作台：正文即時字數（{n}）', '目前 {n} 字（不含空白）'),
 'studio.content_limit': ('工作台：正文長度上限（{n} 已用、{max} 上限）', '已用 {n} / {max} 字元（含空白與換行）'),
 'studio.empty_write': ('工作台：空白章直接撰寫', '直接撰寫'),
 'studio.view_switch_label': ('工作台：本章提示與正文切換群組', '本章檢視'),
 'studio.field_over_limit': ('工作台：欄位超過上限（{limit}）', '有欄位超過 {limit} 字上限，尚未儲存；刪減到上限內就會自動儲存，原文已保留。'),
 'studio.toast_close': ('工作台：關閉錯誤提示', '關閉提示'),
 'studio.title_save_failed': ('工作台：章名儲存失敗', '章名尚未儲存，請再試一次；輸入的章名已保留。'),
 'studio.setting_reverted': ('工作台：設定未儲存已還原', '這項設定沒有儲存成功，已恢復原本的選項，請稍後再試。'),
 'studio.detail_removed': ('工作台：細項已移除', '已移除一個細項。'),
 'studio.detail_undo': ('工作台：復原移除的細項', '復原'),
 'studio.ai_fill_history_link': ('工作台：AI 補完後的變更紀錄連結', '查看或撤回這次 AI 設定變更'),
 'studio.book_delete_type_label': ('刪除作品：輸入書名確認（{title}）', '請輸入書名「{title}」以確認刪除'),
 'publish.state_changed': ('發布：草稿有未發布修改', '已有發布版本，草稿另有未發布的修改；請預覽並發布'),
 'studio.publish_marker_changed': ('工作台章節清單：草稿有未發布修改', '待發布'),
 'studio.publish_marker_new': ('工作台章節清單：尚未發布', '未發布'),
 'studio.regen_mode_label': ('重新生成：模式群組', '生成方式'),
 'studio.gen_stop': ('工作台：停止生成按鈕', '停止生成'),
 'studio.gen_stopping': ('工作台：停止中（{n} 已收到字數）', '正在停止生成…已收到約 {n} 字。'),
 'studio.gen_interrupted': ('工作台：串流中斷確認中', '連線中斷，正在確認伺服器保存的結果…'),
 'studio.gen_stop_pending': ('工作台：停止仍在處理', '伺服器仍在結束這次生成，可以稍後重新整理查看結果。'),
 'studio.gen_stop_reload': ('工作台：重新整理按鈕', '重新整理'),
 'studio.gen_stopped_restored': ('工作台：生成中止並維持原稿', '生成已中止，本章維持原本的內容。'),
 'studio.gen_stopped_completed': ('工作台：生成在停止前已完成', '生成已完成並保存新的內容。'),
 'studio.gen_stopped_partial': ('工作台：中止並保留片段（{n}）', '生成已中止，保留了已收到的 {n} 字草稿。'),
 'studio.gen_stopped_empty': ('工作台：中止且沒有新內容', '生成已中止，沒有保留新的內容。'),
 'studio.gen_stop_billing': ('工作台：中止後的計費說明', '費用依實際送出的文字計算，最多為開始前顯示的預估，未送出的部分不計費；明細可在會員中心查看。'),
 'studio.gen_observing': ('工作台：章節仍在生成中', '本章仍在生成中，結束後會自動更新。'),
 'editing.request_key_renewed': ('編輯：送出識別碼已換新', '這組送出識別碼已用於另一份內容。原稿已保留並換上新的識別碼，確認內容後可以直接再送出一次。'),
 'editing.conflict_existing_link': ('編輯：衝突時查看先前送出的內容', '查看先前送出的內容'),
 'review.conflict_current': ('書評：衝突時顯示的目前版本標題', '目前已儲存的書評'),
 'review.conflict_resubmit': ('書評：版本衝突說明', '這則書評剛有較新的版本，上方是目前已儲存的內容。你的原稿已保留；確認後再次送出，就會以你的原稿更新書評。'),
 'review.rating_placeholder': ('書評：評分請選擇', '請選擇評分'),
 'catalog.tags_invalid_item': ('標籤：指出不合規則的標籤（{tag}）', '標籤「{tag}」不符合規則：每個標籤須為 1 至 20 字，且不能包含控制字元。請修改後再儲存，原稿已保留。'),
 'shop.quantity_pending': ('購物車：數量尚未更新（{name}）', '「{name}」的數量已修改但還沒更新，請先按「更新」確認合計，再送出兌換訂單。'),
 'community.error_page_title': ('社群：操作未完成頁標題', '這個操作沒有完成')}

# 既有鍵的預設改寫：key -> (舊預設, 新預設)。後台改過的列不動。
UPDATES = {'studio.empty_body': ('在右側確認模型與本章提示，按下「生成本章」。', '確認模型與本章提示後按下「生成本章」，或直接撰寫正文。'),
 'studio.character_pick': ('從左邊挑一個角色，或新增一個。', '從角色清單挑一位，或新增一位。'),
 'studio.prop_pick': ('從左邊挑一個物件，或新增一個。', '從物件清單挑一個，或新增一個。'),
 'studio.content_placeholder': ('直接在這裡寫，或先讓 AI 生成再自己潤稿。空一行分段。', '直接在這裡寫，或先讓 AI 生成再自己潤稿。按 Enter 換行就是新的一段。')}


def seed(apps, schema_editor):
    rows = apps.get_model("core", "SiteText").objects.using(schema_editor.connection.alias)
    for key, (description, text) in TEXTS.items():
        rows.get_or_create(key=key, defaults={"description": description, "text": text})
    for key, (old, new) in UPDATES.items():
        rows.filter(key=key, text=old).update(text=new)
    cache.delete("core.site_texts")


class Migration(migrations.Migration):
    dependencies = [("core", "0064_checkout_retry_texts")]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
