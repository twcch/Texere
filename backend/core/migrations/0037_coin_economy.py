"""新增現金兌換金幣比例；使用固定文案快照，保留既有後台自訂內容。"""
from decimal import Decimal

import django.core.validators
from django.core.cache import cache
from django.db import migrations, models


TEXTS = {'coin.unit': ('金幣：單位', '金幣'),
 'coin.amount': ('金幣：數量（{n}）', '{n} 金幣'),
 'coin.balance': ('金幣：錢包餘額標題', '金幣餘額'),
 'coin.credit_balance': ('金幣：AI 額度標題', 'credit 餘額'),
 'coin.topup': ('金幣：儲值入口', '儲值金幣'),
 'coin.buy_credits': ('金幣：購買額度入口', '購買 credit'),
 'coin.flow': ('金幣：付款與使用方式', '現金儲值金幣，再用金幣購買 credit 禮包；AI 生成與對話仍扣 credit。'),
 'coin.plans_lede': ('禮包：金幣購買說明', '使用金幣購買 credit 禮包，credit 永久有效。'),
 'coin.purchase_rule': ('禮包：金幣購買規則', '購買時扣除金幣並立即發放 credit；每款禮包的購買次數與間隔依下方說明。'),
 'coin.buy_pack': ('禮包：金幣購買按鈕', '用金幣購買'),
 'coin.insufficient': ('禮包：金幣不足', '金幣不足，請先儲值。'),
 'coin.purchase_conflict': ('禮包：購買重送衝突', '購買資料已更新，請重新載入禮包頁後再試一次。'),
 'coin.purchased': ('禮包：金幣購買成功（{pack}、{n}、{coins}）', '已使用 {coins} 金幣購買「{pack}」，{n} credits 已入帳。'),
 'coin.steps': ('金幣：購買步驟導覽', '儲值與購買流程'),
 'coin.step_topup': ('金幣：購買流程第一步', '儲值金幣'),
 'coin.step_pack': ('金幣：購買流程第二步', '金幣購買禮包'),
 'coin.step_credit': ('金幣：購買流程第三步', 'credit 入帳'),
 'coin.topup_title': ('金幣：儲值頁標題', '儲值金幣'),
 'coin.topup_lede': ('金幣：儲值頁說明', '透過綠界付款儲值金幣，付款確認後入帳；金幣可用於站內消費。'),
 'coin.rate': ('金幣：目前匯率（{rate}）', 'NT$1＝{rate} 金幣'),
 'coin.rounding_note': ('金幣：取整與訂單說明', '金幣以整數入帳，小數無條件捨去；實際金額與金幣數會顯示於付款訂單。'),
 'coin.amount_label': ('金幣：儲值金額欄位', '儲值金額（新台幣）'),
 'coin.amount_help': ('金幣：儲值金額範圍', '請輸入 NT$2 至 NT$1,000,000 的整數金額。'),
 'coin.submit': ('金幣：送出儲值按鈕', '前往付款儲值'),
 'coin.payment_unavailable': ('金幣：儲值未開放', '目前暫停金幣儲值，請稍後再試。'),
 'coin.topup_steps': ('金幣：儲值步驟導覽', '金幣儲值流程'),
 'coin.step_amount': ('金幣：儲值第一步', '輸入儲值金額'),
 'coin.step_paid': ('金幣：儲值第二步', '完成付款'),
 'coin.step_coins': ('金幣：儲值第三步', '金幣入帳'),
 'coin.paid_title': ('金幣：付款成功標題', '金幣已入帳'),
 'coin.paid_body': ('金幣：付款成功說明（{n}）', '已儲值 {n} 金幣，可前往購買 credit 禮包。'),
 'coin.pending_body': ('金幣：等待付款說明', '付款完成後，系統會向綠界確認並將金幣入帳。若尚未付款，可返回儲值頁重新建立訂單。'),
 'coin.failed_body': ('金幣：付款未完成說明', '這筆付款尚未完成，金幣尚未入帳。請確認付款狀態後，再返回儲值頁重試。'),
 'coin.review_body': ('金幣：人工處理說明', '這筆付款需要人工確認，金幣尚未入帳。請保留訂單編號，聯絡客服協助處理。'),
 'coin.payment_item': ('付款：通用項目欄位', '付款項目'),
 'coin.topup_coins': ('金幣：訂單金幣數', '儲值金幣數'),
 'coin.rate_label': ('金幣：訂單比例', '儲值匯率'),
 'coin.history': ('金幣：流水標題', '金幣異動紀錄'),
 'coin.history_note': ('金幣：流水範圍', '列出最近 20 筆儲值與消費紀錄。'),
 'coin.history_empty': ('金幣：流水空狀態', '尚無金幣異動紀錄。'),
 'coin.history_change': ('金幣：流水增減欄位', '金幣異動'),
 'coin.history_balance': ('金幣：流水結餘欄位', '異動後餘額'),
 'coin.orders_note': ('付款：最近訂單範圍', '列出最近 10 筆現金付款訂單，包含金幣儲值與先前的禮包付款。'),
 'coin.legacy_purchase': ('付款：舊禮包現金紀錄', '先前現金購買'),
 'coin.error_invalid_amount': ('金幣：金額格式錯誤', '請輸入 NT$2 至 NT$1,000,000 的整數金額。'),
 'coin.error_invalid_rate': ('金幣：比例不可用', '目前金幣兌換比例無法使用，請稍後再試。'),
 'coin.error_no_coins': ('金幣：兌換不足一枚', '金額依目前比例不足以兌換 1 金幣，請提高儲值金額。'),
 'coin.error_cash_pack_removed': ('付款：停止現金直接購買禮包', '禮包已改用金幣購買，請先儲值金幣。'),
 'coin.error_rate_changed': ('金幣：報價更新', '兌換比例已更新，請確認新比例後重新送出。'),
 'coin.tx_topup': ('金幣：儲值流水（{coins}、{order}）', '儲值 {coins} 金幣（訂單 {order}）'),
 'coin.checkout_item_name': ('金幣：綠界付款項目（{site_name}、{coins}）', '{site_name} 金幣儲值 {coins} 金幣'),
 'coin.checkout_trade_desc': ('金幣：綠界交易描述（{site_name}）', '{site_name} 金幣儲值')}


def seed_texts(apps, schema_editor):
    SiteText = apps.get_model("core", "SiteText")
    for key, (description, text) in TEXTS.items():
        SiteText.objects.using(schema_editor.connection.alias).get_or_create(
            key=key, defaults={"description": description, "text": text},
        )
    cache.delete("core.site_texts")
    cache.delete("core.site_configuration")


class Migration(migrations.Migration):
    dependencies = [("core", "0036_interface_settings")]
    operations = [
        migrations.AddField(
            model_name="siteconfiguration", name="coins_per_twd",
            field=models.DecimalField(
                "每 NT$1 可購買的金幣數", max_digits=12, decimal_places=4,
                default=Decimal("1.0000"),
                validators=[django.core.validators.MinValueValidator(Decimal("0.0001"))],
                help_text=(
                    "預設 1，即 NT$1＝1 金幣。儲值金額乘以此比例後，小數金幣無條件捨去。"
                    "修改只影響新成立的儲值訂單；已成立訂單依其比例與金幣數快照入帳。"
                    "金幣用來購買 credit 禮包，AI 生成與對話仍消耗 credit。"
                ),
            ),
        ),
        migrations.AddConstraint(
            model_name="siteconfiguration",
            constraint=models.CheckConstraint(
                condition=models.Q(coins_per_twd__gt=0), name="site_coins_per_twd_positive",
            ),
        ),
        migrations.RunPython(seed_texts, migrations.RunPython.noop),
    ]
