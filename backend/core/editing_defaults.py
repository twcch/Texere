"""編輯體驗的可編輯文案：字數計數、離頁提醒、工作台寫作、停止生成與表單欄位錯誤。

新增鍵只放在這個區塊，並同步 core/migrations/0065_editing_ux_texts.py 的凍結副本
（core/test_editing_texts.py 會比對兩者）。被等值測試凍結的既有區塊不在這裡改寫。
"""

EDITING_UX_SITE_TEXTS = {
    "editing.char_count": ("編輯輔助：字數計數（{n} 已用、{max} 上限）", "{n} / {max} 字"),
    "editing.char_near": ("編輯輔助：接近上限的播報（{left} 剩餘）", "剩下 {left} 字可輸入。"),
    "editing.char_over": ("編輯輔助：超過上限的播報（{max}）", "已超過 {max} 字上限，請刪減後再送出；原文已保留。"),
    "editing.char_within": ("編輯輔助：回到上限內的播報", "字數已回到上限內。"),
    # 工作台：正文編輯器
    "studio.content_editor_label": ("工作台：正文編輯器名稱", "章節正文"),
    "studio.content_dblclick_hint": ("工作台：雙擊段落編輯提示", "雙擊任一段落，就能從那裡開始編輯。"),
    "studio.content_word_count": ("工作台：正文即時字數（{n}）", "目前 {n} 字（不含空白）"),
    "studio.content_limit": ("工作台：正文長度上限（{n} 已用、{max} 上限）", "已用 {n} / {max} 字元（含空白與換行）"),
    "studio.empty_write": ("工作台：空白章直接撰寫", "直接撰寫"),
    "studio.view_switch_label": ("工作台：本章提示與正文切換群組", "本章檢視"),
    # 工作台：儲存與錯誤
    "studio.field_over_limit": (
        "工作台：欄位超過上限（{limit}）",
        "有欄位超過 {limit} 字上限，尚未儲存；刪減到上限內就會自動儲存，原文已保留。",
    ),
    "studio.toast_close": ("工作台：關閉錯誤提示", "關閉提示"),
    "studio.title_save_failed": ("工作台：章名儲存失敗", "章名尚未儲存，請再試一次；輸入的章名已保留。"),
    "studio.setting_reverted": ("工作台：設定未儲存已還原", "這項設定沒有儲存成功，已恢復原本的選項，請稍後再試。"),
    "studio.detail_removed": ("工作台：細項已移除", "已移除一個細項。"),
    "studio.detail_undo": ("工作台：復原移除的細項", "復原"),
    "studio.ai_fill_history_link": ("工作台：AI 補完後的變更紀錄連結", "查看或撤回這次 AI 設定變更"),
    "studio.book_delete_type_label": ("刪除作品：輸入書名確認（{title}）", "請輸入書名「{title}」以確認刪除"),
    # 工作台：發布狀態
    "publish.state_changed": ("發布：草稿有未發布修改", "已有發布版本，草稿另有未發布的修改；請預覽並發布"),
    "studio.publish_marker_changed": ("工作台章節清單：草稿有未發布修改", "待發布"),
    "studio.publish_marker_new": ("工作台章節清單：尚未發布", "未發布"),
    # 工作台：停止生成
    "studio.regen_mode_label": ("重新生成：模式群組", "生成方式"),
    "studio.gen_stop": ("工作台：停止生成按鈕", "停止生成"),
    "studio.gen_stopping": ("工作台：停止中（{n} 已收到字數）", "正在停止生成…已收到約 {n} 字。"),
    "studio.gen_interrupted": ("工作台：串流中斷確認中", "連線中斷，正在確認伺服器保存的結果…"),
    "studio.gen_stop_pending": ("工作台：停止仍在處理", "伺服器仍在結束這次生成，可以稍後重新整理查看結果。"),
    "studio.gen_stop_reload": ("工作台：重新整理按鈕", "重新整理"),
    "studio.gen_stopped_restored": ("工作台：生成中止並維持原稿", "生成已中止，本章維持原本的內容。"),
    "studio.gen_stopped_completed": ("工作台：生成在停止前已完成", "生成已完成並保存新的內容。"),
    "studio.gen_stopped_partial": ("工作台：中止並保留片段（{n}）", "生成已中止，保留了已收到的 {n} 字草稿。"),
    "studio.gen_stopped_empty": ("工作台：中止且沒有新內容", "生成已中止，沒有保留新的內容。"),
    "studio.gen_stop_billing": (
        "工作台：中止後的計費說明",
        "費用依實際送出的文字計算，最多為開始前顯示的預估，未送出的部分不計費；明細可在會員中心查看。",
    ),
    "studio.gen_observing": ("工作台：章節仍在生成中", "本章仍在生成中，結束後會自動更新。"),
    # 原生表單：欄位錯誤
    "catalog.tags_invalid_item": (
        "標籤：指出不合規則的標籤（{tag}）",
        "標籤「{tag}」不符合規則：每個標籤須為 1 至 20 字，且不能包含控制字元。請修改後再儲存，原稿已保留。",
    ),
}
