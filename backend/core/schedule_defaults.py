"""排程發布的固定文案（工作台對話框、狀態與排程未執行的原因）。"""
SCHEDULE_SITE_TEXTS = {
    "publish.schedule_label": ("排程發布：時間欄位", "排程發布時間"),
    "publish.schedule_help": ("排程發布：說明", "到了設定的時間，系統會自動發布目前預覽的這份草稿。之後若再修改草稿，到期時不會發布並會提示你重新排程。"),
    "publish.schedule": ("排程發布：按鈕", "排程發布"),
    "publish.scheduled": ("排程發布：完成（{at}）", "已排程於 {at} 發布此預覽版本。"),
    "publish.cancel_schedule": ("排程發布：取消按鈕", "取消排程"),
    "publish.schedule_cancelled": ("排程發布：已取消", "已取消排程，草稿維持不變。"),
    "publish.state_scheduled": ("發布：已排程狀態（{at}）", "已排程發布：{at}"),
    "publish.marker_scheduled": ("工作台章節清單：已排程", "已排程"),
    "publish.schedule_note_conflict": ("排程發布：草稿變更未執行", "排程未執行：草稿在排程後有變更，請重新預覽並排程。"),
    "publish.schedule_note_busy": ("排程發布：生成中未執行", "排程未執行：到期時章節正在生成，請重新排程。"),
    "publish.schedule_note_empty": ("排程發布：空稿未執行", "排程未執行：章節沒有內容。"),
}
