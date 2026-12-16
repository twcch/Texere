"""綠界金流：測試環境提醒、前往付款頁、付款訂單頁與會員中心訂單列表的文案。"""
from django.core.cache import cache
from django.db import migrations

TEXTS = {
    "plans.ecpay_stage_notice": (
        "贊助禮包頁：綠界測試環境提醒",
        "目前串接的是綠界測試環境，不會實際扣款。信用卡請用測試卡號 4311-9522-2222-2222，安全碼任意三碼、有效期限填未來的月份；若出現 3D 驗證，簡訊驗證碼為 1234。",
    ),
    "payment.checkout_title": (
        "前往付款頁：標題",
        "正在前往綠界付款…",
    ),
    "payment.checkout_lede": (
        "前往付款頁：說明",
        "頁面沒有自動跳轉的話，請按下方按鈕。付款完成後會自動回到本站確認入帳。",
    ),
    "payment.checkout_button": (
        "前往付款頁：按鈕",
        "前往綠界付款",
    ),
    "payment.view_order": (
        "前往付款頁：從上一頁回來時的按鈕",
        "查看訂單狀態",
    ),
    "payment.stage_badge": (
        "付款相關頁：測試環境標示",
        "綠界測試環境・不會實際扣款",
    ),
    "payment.order_kicker": (
        "訂單頁：頂部小標",
        "付款訂單",
    ),
    "payment.order_title": (
        "訂單頁：主標題（{no} 為訂單編號）",
        "訂單 {no}",
    ),
    "payment.pending_title": (
        "訂單頁：等待付款標題",
        "等待付款結果",
    ),
    "payment.pending_body": (
        "訂單頁：等待付款說明",
        "如果你已經在綠界完成付款，入帳通常只要幾秒鐘，本頁會自動向綠界確認。還沒付款的話，這張訂單不會扣款；想重新購買請回贊助禮包頁。",
    ),
    "payment.offline_title": (
        "訂單頁：待繳費標題",
        "請在期限內完成繳費",
    ),
    "payment.offline_body": (
        "訂單頁：待繳費說明",
        "依下方資訊完成繳費後，綠界通知一到就會自動入帳，不必回到這一頁。",
    ),
    "payment.paid_title": (
        "訂單頁：已入帳標題",
        "付款成功，已入帳",
    ),
    "payment.paid_body": (
        "訂單頁：已入帳說明（{n} 為點數）",
        "已為你入帳 {n} credits，一次入帳、永久有效。",
    ),
    "payment.failed_title": (
        "訂單頁：付款未完成標題",
        "付款沒有完成",
    ),
    "payment.failed_body": (
        "訂單頁：付款未完成說明",
        "這筆付款沒有成功，沒有扣款，也沒有入帳 credits。可以回贊助禮包頁重新購買。",
    ),
    "payment.review_title": (
        "訂單頁：待人工處理標題",
        "已收到付款，待客服處理",
    ),
    "payment.review_body": (
        "訂單頁：待人工處理說明",
        "我們收到了這筆款項，但它無法自動入帳（例如同一個限購禮包重複付款）。客服會協助退款或處理，請保留這張訂單的編號。",
    ),
    "payment.query_unavailable": (
        "訂單頁：暫時無法查詢",
        "暫時無法向綠界確認付款狀態，稍後重新整理即可；付款成功的通知到達時也會自動入帳。",
    ),
    "payment.label_pack": (
        "訂單頁：贊助禮包",
        "贊助禮包",
    ),
    "payment.label_amount": (
        "訂單頁：金額",
        "金額",
    ),
    "payment.label_credits": (
        "訂單頁：入帳 credits",
        "入帳 credits",
    ),
    "payment.label_status": (
        "訂單頁：狀態",
        "狀態",
    ),
    "payment.label_created": (
        "訂單頁：建立時間",
        "建立時間",
    ),
    "payment.label_paid": (
        "訂單頁：入帳時間",
        "入帳時間",
    ),
    "payment.label_payment_type": (
        "訂單頁：付款方式",
        "付款方式",
    ),
    "payment.label_trade_no": (
        "訂單頁：綠界交易編號",
        "綠界交易編號",
    ),
    "payment.label_bank": (
        "訂單頁：ATM 銀行代碼",
        "銀行代碼",
    ),
    "payment.label_account": (
        "訂單頁：ATM 繳費帳號",
        "繳費帳號",
    ),
    "payment.label_payment_no": (
        "訂單頁：超商繳費代碼",
        "繳費代碼",
    ),
    "payment.label_barcode": (
        "訂單頁：條碼",
        "條碼",
    ),
    "payment.label_expire": (
        "訂單頁：繳費期限",
        "繳費期限",
    ),
    "payment.refresh": (
        "訂單頁：重新整理按鈕",
        "重新整理",
    ),
    "payment.back_to_packs": (
        "訂單頁：回贊助禮包按鈕",
        "回贊助禮包",
    ),
    "payment.to_account": (
        "訂單頁：前往會員中心按鈕",
        "會員中心",
    ),
    "account.orders_title": (
        "會員中心：付款訂單區標題",
        "付款訂單",
    ),
    "account.orders_empty": (
        "會員中心：沒有付款訂單",
        "還沒有付款訂單。",
    ),
}


def add_texts(apps, schema_editor):
    """補上這次新增的文案。用 get_or_create：既有的 key 不覆寫。"""
    SiteText = apps.get_model("core", "SiteText")
    for key, (description, text) in TEXTS.items():
        SiteText.objects.get_or_create(
            key=key, defaults={"description": description, "text": text}
        )
    cache.delete("core.site_texts")


def remove_texts(apps, schema_editor):
    """倒退：刪掉這次新增的文案。"""
    apps.get_model("core", "SiteText").objects.filter(key__in=TEXTS).delete()
    cache.delete("core.site_texts")


class Migration(migrations.Migration):
    dependencies = [("core", "0033_book_duplicate_texts")]
    operations = [migrations.RunPython(add_texts, remove_texts)]
