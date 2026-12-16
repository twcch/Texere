"""章節生成防護的固定文案：串流卡在重複迴圈時的自動停止說明。

新增鍵只放在這個區塊，並由 core/migrations/0077_generation_guard_texts.py 補進資料庫；既有鍵只增不改。
"""
GENERATION_GUARD_SITE_TEXTS = {
    "gen.repetition_stopped": (
        "生成錯誤：偵測到重複輸出而自動停止",
        "模型一直重複同一段文字，已自動停止；重複的部分已刪除，不會保留也不計費。",
    ),
}
