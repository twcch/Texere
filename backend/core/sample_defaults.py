"""參考範文的固定文案（作者頁、表單錯誤、工作台提示）。

新增鍵只放在這個區塊，並由 core/migrations/0076_sample_texts.py 補進資料庫；既有鍵只增不改。
"""
SAMPLE_SITE_TEXTS = {
    "sample.title": ("參考範文：標題", "參考範文"),
    "sample.lede": (
        "參考範文：說明",
        "貼上幾段你期待的小說文字（例如喜歡的作品段落或你自己寫的範例）。之後生成、重寫與擴寫章節時，"
        "模型會參考它們的敘事節奏、句式與語氣，但不會沿用情節與人名。範文只給這本作品的生成使用，"
        "不會公開、不會成為正文，也不另外計費。請只貼上你有權使用的內容。",
    ),
    "sample.back": ("參考範文：返回工作台", "返回工作台"),
    "sample.budget": (
        "參考範文：額度摘要（{count} 篇、{chars} 字、{max_count} 篇上限、{max_chars} 合計上限、{per} 單篇上限）",
        "啟用中的範文 {count} 篇、合計 {chars} 字；全書最多 {max_count} 篇、啟用合計 {max_chars} 字，單篇 {per} 字以內（字數含空白與換行）。",
    ),
    "sample.add_title": ("參考範文：新增區標題", "新增範文"),
    "sample.field_title": ("參考範文：出處欄位", "出處或標題（選填）"),
    "sample.field_title_help": ("參考範文：出處說明", "例如《某某》第三章，或「我自己寫的開場」。"),
    "sample.field_focus": ("參考範文：重點欄位", "想學的重點（選填）"),
    "sample.field_focus_help": ("參考範文：重點說明", "一句話告訴模型要學什麼，例如「短句、節奏快、對白多」。"),
    "sample.field_content": ("參考範文：內容欄位", "範文內容"),
    "sample.field_content_help": ("參考範文：內容說明", "直接貼上一段到一篇的小說文字；按 Enter 換行就是新的一段。"),
    "sample.field_active": ("參考範文：帶入選項", "帶入章節生成"),
    "sample.field_active_help": ("參考範文：帶入說明", "取消勾選會先保留在這裡、不送給模型。"),
    "sample.add": ("參考範文：新增按鈕", "新增範文"),
    "sample.save": ("參考範文：儲存按鈕", "儲存範文"),
    "sample.delete": ("參考範文：刪除按鈕", "刪除"),
    "sample.delete_confirm_title": ("參考範文：刪除確認標題", "確認刪除這篇範文？"),
    "sample.delete_confirm_help": ("參考範文：刪除確認說明", "刪除後無法復原；之後生成章節就不再參考它。"),
    "sample.delete_confirm": ("參考範文：確認刪除按鈕", "確認刪除"),
    "sample.delete_cancel": ("參考範文：取消刪除", "取消"),
    "sample.added": ("參考範文：新增成功", "已新增範文。"),
    "sample.conflict": ("參考範文：存檔衝突", "其他分頁已更新這篇範文，這裡的修改尚未儲存。請先複製要保留的文字，再重新載入頁面。"),
    "sample.saved": ("參考範文：儲存成功", "範文已儲存。"),
    "sample.deleted": ("參考範文：刪除成功", "已刪除範文。"),
    "sample.duplicate_existing": ("參考範文：重複新增提示", "這篇範文的內容已經在清單裡，沒有重複新增。"),
    "sample.error_required": ("參考範文錯誤：內容空白", "請貼上範文內容。"),
    "sample.error_too_long": ("參考範文錯誤：單篇超長（{per}）", "範文超過單篇 {per} 字上限，請刪減後再儲存；原文已保留。"),
    "sample.error_too_many": ("參考範文錯誤：篇數超限（{max_count}）", "全書最多 {max_count} 篇範文，請先刪除一篇再新增；原文已保留。"),
    "sample.error_budget": ("參考範文錯誤：合計超限（{max_chars}）", "啟用中的範文合計會超過 {max_chars} 字，請先停用或刪減其他範文；原文已保留。"),
    "sample.error_duplicate": ("參考範文錯誤：與他篇相同", "另一篇範文已有相同內容；原文已保留。"),
    "sample.error_busy": ("參考範文錯誤：儲存衝突", "目前有另一筆修改正在儲存，請稍後再試；原文已保留。"),
    "sample.untitled": ("參考範文：未命名（{n}）", "範文 {n}"),
    "sample.chars": ("參考範文：字數（{n}）", "{n} 字"),
    "sample.inactive_tag": ("參考範文：未帶入標記", "未帶入"),
    "sample.empty": ("參考範文：沒有範文", "還沒有範文。貼上第一篇，之後生成章節就會參考它的文風。"),
    "studio.sample_hint": ("工作台：已帶入範文（{count} 篇、{chars} 字）", "已帶入 {count} 篇參考範文（約 {chars} 字），不另計費。"),
    "studio.sample_none": ("工作台：尚無範文", "尚未提供參考範文；想讓文風更貼近期待，可到「參考範文」頁貼上範例。"),
}
