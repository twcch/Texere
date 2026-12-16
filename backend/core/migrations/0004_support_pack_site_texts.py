"""方案制改成贊助禮包：把訂閱相關的文案整批換成一次性禮包的說法。

站上已經沒有月費與每月配額，前台的每一句話都要跟著改口，
否則會員會以為自己買的是訂閱。
"""
from django.core.cache import cache
from django.db import migrations


# 只替換仍等於舊版預設值的內容；曾在後台改寫過的文案完整保留。
CHANGES = {
    "nav.plans": ("方案", "導覽列：贊助禮包", "贊助禮包"),
    "nav.topup": ("加值", "導覽列：贊助連結", "贊助"),
    "home.plans_title": ("方案", "首頁：贊助禮包區標題", "贊助禮包"),
    "home.plans_link": ("查看完整計費 →", "首頁：贊助禮包區連結", "查看全部禮包 →"),
    "library.used_this_month": ("本月已用", "我的書櫃：累計已用", "累計已用"),
    "library.current_plan": ("目前方案", "我的書櫃：已購禮包", "已購禮包"),
    "library.topup": ("前往加值", "我的書櫃：查看贊助禮包按鈕", "查看贊助禮包"),
    "plans.kicker": ("方案與計費", "贊助禮包頁：頂部小標", "贊助禮包與計費"),
    "plans.title": ("按字計費，明碼標價。", "贊助禮包頁：主標題", "一次贊助，繼續把故事寫下去。"),
    "plans.lede": (
        "每一次調用模型，依實際生成字數與模型費率扣除 credit。訂閱方案每月配給 credit，用罄可隨時加值點數包，兩者並行。",
        "贊助禮包頁：主段落",
        "每一次調用模型，依實際生成字數與模型費率扣除 credit。購買贊助禮包後，所含 credit 會一次入帳且永久有效，不會定期刷新，也不會過期。",
    ),
    "plans.popular": ("最受歡迎", "贊助禮包頁：推薦標籤", "推薦"),
    "plans.current": ("目前方案", "贊助禮包頁：已購買狀態", "已購買"),
    "plans.choose": ("選擇此方案", "贊助禮包頁：購買按鈕", "購買贊助禮包"),
    "plans.packs_title": ("Credit 加值包", "贊助禮包頁：禮包標題", "贊助禮包"),
    "plans.buy": ("購買", "贊助禮包頁：購買按鈕", "購買贊助禮包"),
    "plans.bought": ("已加值 ✓", "贊助禮包頁：等待再次購買按鈕", "已購買，等待再次購買"),
    "dialog.insufficient_body": (
        "目前餘額 {balance} credits，不足以完成這次生成。加值點數包，或升級訂閱方案以取得每月配額。",
        "餘額不足對話框：內文（{balance} 為餘額）",
        "目前餘額 {balance} credits，不足以完成這次生成。你可以查看目前開放的贊助禮包；購得的 credit 會一次入帳且永久有效。",
    ),
    "dialog.topup": ("前往加值", "餘額不足對話框：查看禮包按鈕", "查看贊助禮包"),
    "auth.register_lede": (
        "建立帳號即獲得免費方案的每月 credit 配額，立刻開始你的第一部作品。",
        "註冊頁：說明",
        "建立帳號時會一次獲得 {n} credits，之後不會再次發放；立刻開始你的第一部作品。",
    ),
    "auth.welcome_grant": (
        "註冊禮：{plan}方案每月配額",
        "註冊：一次性基礎 credit 入帳紀錄（{n} 為點數）",
        "註冊基礎 credit（一次性）+{n}",
    ),
    "account.plan": ("目前方案", "會員中心：贊助禮包購買次數", "已購禮包"),
    "account.plan_expires": ("方案到期", "會員中心：credit 效期", "Credit 效期"),
    "account.plan_no_expiry": ("不到期", "會員中心：credit 永久有效", "永久有效"),
    "library.plan_monthly": ("每月 {n}", "我的書櫃：已購禮包數（{n} 為數量）", "{n} 份"),
    "plans.per_month": ("/ 月", "贊助禮包卡片：一次性售價單位", "一次性"),
    "plans.monthly_line": ("每月 {n} credits", "贊助禮包卡片：一次性 credit（{n} 為點數）", "一次獲得 {n} credits"),
    "plans.current_until": (
        "目前方案 · {date} 到期",
        "贊助禮包卡片：再次購買時間（{date} 為可購買日）",
        "已購買 · {date} 後可再次購買",
    ),
    "plans.locked": ("方案生效中", "贊助禮包卡片：目前不可購買", "目前無法購買"),
    "plans.switched": (
        "已切換至「{plan}」，本期配額 +{n} credits。",
        "購買禮包：credit 已入帳（{plan} 禮包名、{n} 點數）",
        "已購買「{plan}」，一次入帳 +{n} credits；credit 永久有效。",
    ),
    "plans.switched_no_grant": (
        "已切換至「{plan}」。本期已發放 {n} credits，已達本方案的月配額，這次不補發；{date} 起算下一期。",
        "購買禮包：尚未到再次購買日（{plan} 禮包名、{date} 可購買日）",
        "「{plan}」目前無法再次購買；請於 {date} 後再試。既有 credit 不受影響且永久有效。",
    ),
    "plans.locked_note": (
        "目前方案將於 {date} 到期，屆時自動退回「{plan}」，之後才能再選擇其他方案。",
        "贊助禮包頁：購買間隔提示（{date} 為可購買日、{plan} 為禮包名）",
        "「{plan}」已購買；若此禮包設定購買間隔，需等到 {date} 後才能再次購買。",
    ),
    "plans.locked_error": (
        "目前方案要到 {date} 才到期，退回「{plan}」後才能再選擇其他方案。",
        "購買禮包：尚未到再次購買日（{date} 為可購買日、{plan} 為禮包名）",
        "「{plan}」目前無法購買；可再次購買時間為 {date}。",
    ),
    "tx.plan_change": ("切換方案：{plan}", "交易紀錄：購買贊助禮包（{plan} 為禮包名）", "購買贊助禮包：{plan}"),
    "tx.topup": ("加值 {n} credits", "交易紀錄：購買贊助禮包（{n} 為點數）", "贊助禮包入帳 {n} credits"),
}


NEW_TEXTS = {
    "plans.purchase_rule": (
        "贊助禮包頁：購買間隔說明",
        "每項禮包的購買間隔由站方設定：間隔 N 天表示自上次成功購買起，滿 N 天後可再次購買；間隔 0 天表示每個帳號僅能購買一次。",
    ),
    "plans.rates_empty": ("贊助禮包頁：沒有模型費率", "目前沒有可用的模型費率。"),
    "plans.credit_permanent": ("贊助禮包頁：credit 效期", "一次性入帳 · 永久有效"),
    "plans.bought_once": ("贊助禮包頁：每帳號限購一次且已購買", "每帳號限購一次 · 已購買"),
    "plans.next_eligible": ("贊助禮包頁：可再次購買時間（{date} 為時間）", "{date} 後可再次購買"),
    "plans.purchased": (
        "購買贊助禮包：成功訊息（{pack} 為禮包名、{n} 為入帳點數）",
        "已購買「{pack}」，一次入帳 +{n} credits；credit 永久有效。",
    ),
    "plans.empty": ("贊助禮包頁：沒有禮包", "目前沒有可購買的贊助禮包。"),
    "library.credit_validity": ("我的書櫃：credit 效期", "Credit 效期"),
    "library.credit_permanent": ("我的書櫃：credit 永久有效", "永久有效"),
    "library.last_purchase": ("我的書櫃：最近購買禮包", "最近購買"),
    "auth.credit_note": ("註冊頁：credit 效期說明", "基礎 credit 與日後購買的禮包 credit 都永久有效，不會過期。"),
    "account.credit_validity": ("會員中心：credit 效期", "Credit 效期"),
    "account.purchase_unit": ("會員中心：已購禮包數（{n} 為數量）", "{n} 份"),
    "account.last_purchase": ("會員中心：最近購買禮包", "最近購買"),
}


def apply_support_pack_texts(apps, schema_editor):
    """套用這次的文案調整；已經存在的 key 不覆寫，後台編過的內容一個字都不動。"""
    SiteText = apps.get_model("core", "SiteText")
    for key, (old_text, new_description, new_text) in CHANGES.items():
        SiteText.objects.filter(key=key, text=old_text).update(
            description=new_description,
            text=new_text,
        )
    for key, (description, text) in NEW_TEXTS.items():
        SiteText.objects.get_or_create(
            key=key,
            defaults={"description": description, "text": text},
        )
    cache.delete("core.site_texts")


def restore_subscription_texts(apps, schema_editor):
    """倒退：刪掉這次新增的文案。"""
    SiteText = apps.get_model("core", "SiteText")
    for key, (old_text, new_description, new_text) in CHANGES.items():
        SiteText.objects.filter(key=key, text=new_text).update(text=old_text)
    for key, (description, text) in NEW_TEXTS.items():
        SiteText.objects.filter(
            key=key,
            description=description,
            text=text,
        ).delete()
    cache.delete("core.site_texts")


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0003_registration_credits"),
    ]

    operations = [
        migrations.RunPython(apply_support_pack_texts, restore_subscription_texts),
    ]
