"""前台不再稱「贊助方案／贊助禮包」，改稱「購買 credit／credit 禮包」。

只改仍停在舊預設值的文案內容；營運端已自行改過的文字不動。位置說明一律更新，
讓後台看得出這些鍵現在對應的是 credit 禮包頁；倒退時文字與位置說明都換回去。
"""
from django.core.cache import cache
from django.db import migrations

# key -> (舊位置說明, 新位置說明, 舊預設文字, 新預設文字)
RENAMES = {
    "nav.plans": ("導覽列：贊助方案", "導覽列：購買 credit", "贊助方案", "購買 credit"),
    "home.plans_title": ("首頁：贊助禮包區標題", "首頁：credit 禮包區標題", "贊助禮包", "credit 禮包"),
    "home.plans_link": (
        "首頁：贊助禮包區連結", "首頁：credit 禮包區連結", "查看全部禮包 →", "查看全部 credit 禮包 →",
    ),
    "library.topup": ("我的書櫃：查看贊助禮包按鈕", "我的書櫃：購買 credit 按鈕", "查看贊助禮包", "購買 credit"),
    "plans.kicker": ("贊助禮包頁：頂部小標", "credit 禮包頁：頂部小標", "贊助禮包與計費", "購買 credit 與計費"),
    "plans.title": (
        "贊助禮包頁：主標題", "credit 禮包頁：主標題",
        "一次贊助，繼續把故事寫下去。", "補充 credit，繼續把故事寫下去。",
    ),
    "plans.lede": (
        "贊助禮包頁：主段落", "credit 禮包頁：主段落",
        "每一次調用模型，依實際生成字數與模型費率扣除 credit。"
        "購買贊助禮包後，所含 credit 會一次入帳且永久有效，不會定期補發，也不會過期。",
        "每一次調用模型，依實際生成字數與模型費率扣除 credit。"
        "購買 credit 禮包後，所含 credit 會一次入帳且永久有效，不會定期補發，也不會過期。",
    ),
    "plans.packs_title": ("贊助禮包頁：禮包標題", "credit 禮包頁：禮包標題", "贊助禮包", "credit 禮包"),
    "plans.buy": ("贊助禮包頁：購買按鈕", "credit 禮包頁：購買按鈕", "購買贊助禮包", "購買 credit 禮包"),
    "plans.empty": (
        "贊助禮包頁：沒有禮包", "credit 禮包頁：沒有禮包",
        "目前沒有可購買的贊助禮包。", "目前沒有可購買的 credit 禮包。",
    ),
    "payment.pending_body": (
        "訂單頁：等待付款說明", "訂單頁：等待付款說明",
        "如果你已經在綠界完成付款，入帳通常只要幾秒鐘，本頁會自動向綠界確認。"
        "還沒付款的話，這張訂單不會扣款；想重新購買請回贊助禮包頁。",
        "如果你已經在綠界完成付款，入帳通常只要幾秒鐘，本頁會自動向綠界確認。"
        "還沒付款的話，這張訂單不會扣款；想重新購買請回 credit 禮包頁。",
    ),
    "payment.failed_body": (
        "訂單頁：付款未完成說明", "訂單頁：付款未完成說明",
        "這筆付款沒有成功，沒有扣款，也沒有入帳 credits。可以回贊助禮包頁重新購買。",
        "這筆付款沒有成功，沒有扣款，也沒有入帳 credits。可以回 credit 禮包頁重新購買。",
    ),
    "payment.label_pack": ("訂單頁：贊助禮包", "訂單頁：credit 禮包", "贊助禮包", "credit 禮包"),
    "payment.back_to_packs": (
        "訂單頁：回贊助禮包按鈕", "訂單頁：回 credit 禮包按鈕", "回贊助禮包", "回 credit 禮包",
    ),
    "dialog.insufficient_body": (
        "餘額不足對話框：內文（{balance} 為餘額）", "餘額不足對話框：內文（{balance} 為餘額）",
        "目前餘額 {balance} credits，不足以完成這次生成。你可以查看目前開放的贊助禮包；"
        "購得的 credit 會一次入帳且永久有效。",
        "目前餘額 {balance} credits，不足以完成這次生成。你可以查看目前開放的 credit 禮包；"
        "購得的 credit 會一次入帳且永久有效。",
    ),
    "dialog.topup": (
        "餘額不足對話框：查看禮包按鈕", "餘額不足對話框：查看禮包按鈕", "查看贊助禮包", "查看 credit 禮包",
    ),
    "tx.plan_change": (
        "交易紀錄：購買贊助禮包（{plan} 為禮包名）", "交易紀錄：購買 credit 禮包（{plan} 為禮包名）",
        "購買贊助禮包：{plan}", "購買 credit 禮包：{plan}",
    ),
    "plans.error_authentication_required": (
        "禮包購買錯誤：未登入", "禮包購買錯誤：未登入", "請先登入再購買贊助禮包。", "請先登入再購買 credit 禮包。",
    ),
    "plans.error_inactive": (
        "禮包購買錯誤：停用", "禮包購買錯誤：停用", "這個贊助禮包目前未啟用。", "這個 credit 禮包目前未啟用。",
    ),
    "plans.error_not_started": (
        "禮包購買錯誤：尚未開賣", "禮包購買錯誤：尚未開賣",
        "這個贊助禮包尚未開始販售。", "這個 credit 禮包尚未開始販售。",
    ),
    "plans.error_ended": (
        "禮包購買錯誤：停售", "禮包購買錯誤：停售", "這個贊助禮包已結束販售。", "這個 credit 禮包已結束販售。",
    ),
    "plans.error_already_purchased": (
        "禮包購買錯誤：終身限購", "禮包購買錯誤：終身限購",
        "每個帳號只能購買這個贊助禮包一次。", "每個帳號只能購買這個 credit 禮包一次。",
    ),
    "plans.error_purchase_cooldown": (
        "禮包購買錯誤：回購冷卻", "禮包購買錯誤：回購冷卻",
        "尚未到這個贊助禮包的再次購買時間。", "尚未到這個 credit 禮包的再次購買時間。",
    ),
    "plans.error_not_found": (
        "禮包購買錯誤：找不到禮包", "禮包購買錯誤：找不到禮包", "找不到這個贊助禮包。", "找不到這個 credit 禮包。",
    ),
    "plans.error_unavailable": (
        "禮包購買錯誤：其他不可購買原因", "禮包購買錯誤：其他不可購買原因",
        "目前無法購買這個贊助禮包。", "目前無法購買這個 credit 禮包。",
    ),
}

# 只改位置說明、不改文字的鍵：key -> (舊位置說明, 新位置說明)
DESCRIPTION_ONLY = {
    "plans.purchase_rule": ("贊助禮包頁：購買間隔說明", "credit 禮包頁：購買間隔說明"),
    "plans.popular": ("贊助禮包頁：推薦標籤", "credit 禮包頁：推薦標籤"),
    "plans.rates_title": ("贊助禮包頁：模型費率標題", "credit 禮包頁：模型費率標題"),
    "plans.rates_model": ("贊助禮包頁：費率表－模型", "credit 禮包頁：費率表－模型"),
    "plans.rates_vendor": ("贊助禮包頁：費率表－供應商", "credit 禮包頁：費率表－供應商"),
    "plans.rates_per_k": ("贊助禮包頁：費率表－每千字", "credit 禮包頁：費率表－每千字"),
    "plans.rates_per_ch": (
        "贊助禮包頁：費率表－每章約（{n} 為字數）", "credit 禮包頁：費率表－每章約（{n} 為字數）",
    ),
    "plans.rates_empty": ("贊助禮包頁：沒有模型費率", "credit 禮包頁：沒有模型費率"),
    "plans.credit_permanent": ("贊助禮包頁：credit 效期", "credit 禮包頁：credit 效期"),
    "plans.bought": ("贊助禮包頁：等待再次購買按鈕", "credit 禮包頁：等待再次購買按鈕"),
    "plans.bought_once": ("贊助禮包頁：每帳號限購一次且已購買", "credit 禮包頁：每帳號限購一次且已購買"),
    "plans.next_eligible": (
        "贊助禮包頁：可再次購買時間（{date} 為時間）", "credit 禮包頁：可再次購買時間（{date} 為時間）",
    ),
    "plans.purchased": (
        "購買贊助禮包：成功訊息（{pack} 為禮包名、{n} 為入帳點數）",
        "購買 credit 禮包：成功訊息（{pack} 為禮包名、{n} 為入帳點數）",
    ),
    "plans.demo_purchase_notice": ("贊助禮包頁：開發環境模擬購買提醒", "credit 禮包頁：開發環境模擬購買提醒"),
    "plans.payment_unavailable": ("贊助禮包頁：金流未啟用按鈕", "credit 禮包頁：金流未啟用按鈕"),
    "plans.payment_unavailable_message": ("贊助禮包頁：拒絕未驗證付款訊息", "credit 禮包頁：拒絕未驗證付款訊息"),
    "plans.ecpay_stage_notice": ("贊助禮包頁：綠界測試環境提醒", "credit 禮包頁：綠界測試環境提醒"),
    "plans.per_month": ("贊助禮包卡片：一次性售價單位", "credit 禮包卡片：一次性售價單位"),
    "plans.monthly_line": ("贊助禮包卡片：一次性 credit（{n} 為點數）", "credit 禮包卡片：一次性 credit（{n} 為點數）"),
    "plans.locked": ("贊助禮包卡片：目前不可購買", "credit 禮包卡片：目前不可購買"),
    "account.plan": ("會員中心：贊助禮包購買次數", "會員中心：credit 禮包購買次數"),
}


def rename_copy(apps, schema_editor):
    """把仍是舊預設值的文案換成新文字；位置說明一律更新。"""
    SiteText = apps.get_model("core", "SiteText")
    rows = SiteText.objects.using(schema_editor.connection.alias)
    for key, (_old_description, description, old_text, new_text) in RENAMES.items():
        rows.filter(key=key, text=old_text).update(text=new_text)
        rows.filter(key=key).update(description=description)
    for key, (_old_description, description) in DESCRIPTION_ONLY.items():
        rows.filter(key=key).update(description=description)
    cache.delete("core.site_texts")


def restore_copy(apps, schema_editor):
    """倒退：文字換回舊預設（營運端改過的仍不動），位置說明也換回舊的。"""
    SiteText = apps.get_model("core", "SiteText")
    rows = SiteText.objects.using(schema_editor.connection.alias)
    for key, (old_description, _description, old_text, new_text) in RENAMES.items():
        rows.filter(key=key, text=new_text).update(text=old_text)
        rows.filter(key=key).update(description=old_description)
    for key, (old_description, _description) in DESCRIPTION_ONLY.items():
        rows.filter(key=key).update(description=old_description)
    cache.delete("core.site_texts")


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0039_coin_exchange_texts"),
    ]

    operations = [
        migrations.RunPython(rename_copy, restore_copy),
    ]
