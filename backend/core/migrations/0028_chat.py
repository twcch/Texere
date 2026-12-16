
"""AI 對話：全站設定的開關與預扣字數、視窗文案，以及助手的系統提示詞。"""
from django.core.cache import cache
from django.db import migrations, models


TEXTS = {
    "chat.launcher": ("對話：右下角按鈕（滑鼠提示與朗讀）", "問問 AI"),
    "chat.title": ("對話：視窗標題", "寫作助手"),
    "chat.new": ("對話：開新對話按鈕", "開新對話"),
    "chat.history": ("對話：歷史對話按鈕", "歷史對話"),
    "chat.close": ("對話：關閉按鈕", "關閉"),
    "chat.back": ("對話：從歷史清單返回", "返回對話"),
    "chat.delete": ("對話：刪除這則對話", "刪除"),
    "chat.delete_confirm": ("對話：刪除前的確認訊息", "刪除這則對話？刪掉之後就找不回來了。"),
    "chat.empty_title": ("對話：空白對話的招呼標題", "聊聊你正在寫的東西"),
    "chat.empty_body": (
        "對話：空白對話的說明",
        "構思、卡稿、取名、潤句都可以問。這則對話裡的往來 AI 會一路記得；"
        "換到新對話就從頭開始，不會記得這裡說過什麼。",
    ),
    "chat.no_history": ("對話：還沒有任何歷史對話", "還沒有其他對話。"),
    "chat.placeholder": ("對話：輸入框提示文字", "想聊什麼？Enter 送出，Shift+Enter 換行"),
    "chat.send": ("對話：送出按鈕", "送出"),
    "chat.stop": ("對話：回覆中的停止按鈕", "停止"),
    "chat.model_label": ("對話：模型選單的朗讀名稱", "選擇模型"),
    "chat.rate": ("對話：模型費率說明（{n} 為每千字 credits）", "{n} credits / 千字"),
    "chat.estimate": (
        "對話：單次預扣說明（{n} 為 credits）",
        "每則回覆預扣 {n} credits，依實際回覆字數多退少補",
    ),
    "chat.thinking": ("對話：等待回覆時的狀態文字", "正在想…"),
    "chat.cost": ("對話：單則回覆的實扣標示（{n} 為 credits）", "扣 {n} credits"),
    "chat.disabled": ("對話 API：功能已關閉", "AI 對話目前未開放。"),
    "chat.busy": ("對話 API：同一則對話回覆中", "這則對話正在回覆中，請稍候。"),
    "chat.empty_message": ("對話 API：送出空白訊息", "請先輸入內容再送出。"),
    "chat.too_many": (
        "對話 API：對話則數已達上限（{n} 為上限）",
        "對話已達 {n} 則上限，請先刪掉幾則舊的。",
    ),
    "chat.error_network": ("對話：連線中斷的提示", "連線中斷，請再試一次。"),
    "tx.chat": ("交易紀錄：AI 對話（{title} 為對話標題）", "AI 對話（{title}）"),
}


def seed(apps, schema_editor):
    """補上視窗文案與助手提示詞。既有的一律不動——後台改過的內容是營運端的資產。"""
    SiteText = apps.get_model("core", "SiteText")
    for key, (description, text) in TEXTS.items():
        SiteText.objects.get_or_create(
            key=key, defaults={"description": description, "text": text}
        )

    from core.prompt_defaults import CHAT_ASSISTANT, DEFAULT_SYSTEM_PROMPTS

    SystemPrompt = apps.get_model("core", "SystemPrompt")
    name, description, body = DEFAULT_SYSTEM_PROMPTS[CHAT_ASSISTANT]
    SystemPrompt.objects.get_or_create(
        key=CHAT_ASSISTANT,
        defaults={
            "name": name,
            "description": description,
            "text": body,
            "sort_order": len(DEFAULT_SYSTEM_PROMPTS),
        },
    )
    cache.delete("core.site_texts")
    cache.delete("core.system_prompts")
    cache.delete("core.site_configuration")


def unseed(apps, schema_editor):
    """倒退：刪掉對話視窗的文案與「AI 對話助手」那一則提示詞。"""
    from core.prompt_defaults import CHAT_ASSISTANT

    apps.get_model("core", "SiteText").objects.filter(key__in=TEXTS).delete()
    apps.get_model("core", "SystemPrompt").objects.filter(key=CHAT_ASSISTANT).delete()
    cache.delete("core.site_texts")
    cache.delete("core.system_prompts")
    cache.delete("core.site_configuration")


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0027_maintenance_mode'),
    ]

    operations = [
        migrations.AddField(
            model_name='siteconfiguration',
            name='chat_enabled',
            field=models.BooleanField(default=True, help_text='關閉後，右下角的對話按鈕不再出現，已送出的對話也不能再取得回覆（歷史仍保留）。', verbose_name='開放 AI 對話'),
        ),
        migrations.AddField(
            model_name='siteconfiguration',
            name='chat_estimate_chars',
            field=models.PositiveIntegerField(default=1200, help_text='每次回覆先照這個字數預扣 credits，跑完再依實際回覆字數多退少補。預扣同時是單次上限——模型回得再長也不加收。', verbose_name='單次回覆預扣字數'),
        ),
        migrations.RunPython(seed, unseed),
    ]
