"""金幣兌換：導覽列連結與商品頁、購物車、兌換訂單的文案。

TEXTS 是 core.defaults 在此時的固定快照，只補缺、不覆寫後台已編輯的內容；
之後文案若有調整，另開新的 migration，這裡不再改動。
"""
from django.core.cache import cache
from django.db import migrations


TEXTS = {'nav.coins': ('導覽列：金幣儲值', '金幣儲值'),
 'nav.exchange': ('導覽列：金幣兌換', '金幣兌換'),
 'shop.kicker': ('金幣兌換：商品頁 kicker', '金幣兌換'),
 'shop.title': ('金幣兌換：商品頁標題', '用金幣兌換心儀好物。'),
 'shop.lede': ('金幣兌換：商品頁說明', '以金幣兌換站內商品；送出訂單後由營運人員人工處理，進度可在「我的兌換訂單」查看。'),
 'shop.flow': ('金幣兌換：流程提示', '儲值金幣 → 加入購物車 → 送出訂單 → 營運人員處理。金幣於送出訂單時扣除。'),
 'shop.steps': ('金幣兌換：步驟導覽', '金幣兌換流程'),
 'shop.step_pick': ('金幣兌換：第一步', '挑選商品'),
 'shop.step_cart': ('金幣兌換：第二步', '確認購物車'),
 'shop.step_submit': ('金幣兌換：第三步', '送出訂單'),
 'shop.step_handle': ('金幣兌換：第四步', '等待處理'),
 'shop.products_title': ('金幣兌換：商品清單標題', '兌換商品'),
 'shop.empty': ('金幣兌換：沒有商品', '目前沒有可兌換的商品。'),
 'shop.price_label': ('金幣兌換：價格欄位', '兌換價格'),
 'shop.stock_unlimited': ('金幣兌換：不限量', '數量不限'),
 'shop.stock_left': ('金幣兌換：剩餘庫存（{n}）', '剩餘 {n} 件'),
 'shop.sold_out': ('金幣兌換：已兌換完畢', '已兌換完畢'),
 'shop.limit_per_order': ('金幣兌換：每筆限購（{n}）', '每筆訂單最多 {n} 件'),
 'shop.sale_inactive': ('金幣兌換：未上架', '目前未上架'),
 'shop.sale_not_started': ('金幣兌換：尚未開始（{at}）', '{at} 開始兌換'),
 'shop.sale_ended': ('金幣兌換：已結束', '兌換已結束'),
 'shop.sale_until': ('金幣兌換：兌換期限（{at}）', '兌換至 {at}'),
 'shop.sale_available': ('金幣兌換：開放中', '開放兌換中'),
 'shop.quantity': ('金幣兌換：數量欄位', '數量'),
 'shop.add_to_cart': ('金幣兌換：加入購物車按鈕', '加入購物車'),
 'shop.added': ('金幣兌換：已加入購物車（{name}）', '已將「{name}」加入購物車。'),
 'shop.login_to_add': ('金幣兌換：匿名訪客的登入連結', '登入後加入購物車'),
 'shop.view_cart': ('金幣兌換：查看購物車連結', '查看購物車'),
 'shop.cart_count': ('金幣兌換：購物車件數（{n}）', '購物車 {n} 件'),
 'shop.in_cart': ('金幣兌換：商品卡上的購物車數量（{n}）', '購物車已有 {n} 件'),
 'shop.cart_kicker': ('購物車：kicker', '購物車'),
 'shop.cart_title': ('購物車：標題', '確認兌換內容'),
 'shop.cart_lede': ('購物車：說明', '送出後立即扣除金幣，訂單由營運人員人工處理；送出前可先調整數量或移除商品。'),
 'shop.cart_empty': ('購物車：空狀態', '購物車還是空的。'),
 'shop.cart_item': ('購物車：商品欄位', '商品'),
 'shop.cart_unit_price': ('購物車：單價欄位', '單價'),
 'shop.cart_quantity': ('購物車：數量欄位', '數量'),
 'shop.cart_subtotal': ('購物車：小計欄位', '小計'),
 'shop.cart_update': ('購物車：更新數量按鈕', '更新'),
 'shop.cart_remove': ('購物車：移除按鈕', '移除'),
 'shop.cart_removed': ('購物車：已移除（{name}）', '已移除「{name}」。'),
 'shop.cart_updated': ('購物車：已更新數量（{name}）', '已更新「{name}」的數量。'),
 'shop.cart_total': ('購物車：合計', '合計'),
 'shop.cart_balance': ('購物車：目前金幣餘額', '目前金幣餘額'),
 'shop.cart_after': ('購物車：兌換後餘額', '兌換後餘額'),
 'shop.cart_problem_unavailable': ('購物車：商品無法兌換', '此商品目前無法兌換，請移除後再送出。'),
 'shop.cart_problem_sold_out': ('購物車：商品已兌換完畢', '此商品已兌換完畢，請移除後再送出。'),
 'shop.cart_problem_insufficient_stock': ('購物車：庫存不足', '庫存不足，請調整數量。'),
 'shop.cart_problem_quantity_limit': ('購物車：超過限購', '超過每筆訂單限購數量，請調整數量。'),
 'shop.note_label': ('購物車：備註欄位', '備註（收件資訊或聯絡方式）'),
 'shop.note_help': ('購物車：備註說明', '最多 500 字，營運人員處理訂單時會參考。'),
 'shop.submit_order': ('購物車：送出訂單按鈕', '送出兌換訂單'),
 'shop.submit_note': ('購物車：送出前提醒', '送出後立即扣除金幣，訂單將由營運人員人工處理。'),
 'shop.continue_shopping': ('購物車：回商品頁', '繼續挑選商品'),
 'shop.insufficient': ('購物車：金幣不足', '金幣不足，請先儲值。'),
 'shop.orders_kicker': ('兌換訂單列表：kicker', '兌換訂單'),
 'shop.orders_title': ('兌換訂單列表：標題', '我的兌換訂單'),
 'shop.orders_lede': ('兌換訂單列表：說明', '查看每一筆兌換訂單的處理進度；已取消的訂單，金幣已退回錢包。'),
 'shop.orders_note': ('兌換訂單列表：範圍', '列出最近 50 筆兌換訂單。'),
 'shop.orders_empty': ('兌換訂單列表：空狀態', '還沒有兌換訂單。'),
 'shop.order_no': ('兌換訂單：訂單編號欄位', '訂單編號'),
 'shop.order_items': ('兌換訂單：商品欄位', '商品'),
 'shop.order_total': ('兌換訂單：扣除金幣欄位', '扣除金幣'),
 'shop.order_items_summary': ('兌換訂單：件數摘要（{n}）', '{n} 件商品'),
 'shop.order_kicker': ('兌換訂單明細：kicker', '兌換訂單'),
 'shop.order_title': ('兌換訂單明細：標題（{no}）', '訂單 {no}'),
 'shop.order_placed': ('兌換訂單：送出成功（{coins}）', '兌換訂單已送出，已扣除 {coins} 金幣，營運人員將盡快處理。'),
 'shop.status_pending': ('兌換訂單狀態：待處理', '待處理'),
 'shop.status_processing': ('兌換訂單狀態：處理中', '處理中'),
 'shop.status_completed': ('兌換訂單狀態：已完成', '已完成'),
 'shop.status_cancelled': ('兌換訂單狀態：已取消', '已取消・金幣已退回'),
 'shop.pending_body': ('兌換訂單明細：待處理說明', '訂單已送出並扣除金幣，營運人員將盡快處理。'),
 'shop.processing_body': ('兌換訂單明細：處理中說明', '營運人員正在處理這筆訂單，完成後狀態會更新。'),
 'shop.completed_body': ('兌換訂單明細：已完成說明', '這筆訂單已處理完成，感謝您的兌換。'),
 'shop.cancelled_body': ('兌換訂單明細：已取消說明', '這筆訂單已取消，扣除的金幣已全額退回錢包。'),
 'shop.label_created': ('兌換訂單明細：建立時間', '建立時間'),
 'shop.label_processed': ('兌換訂單明細：開始處理時間', '開始處理'),
 'shop.label_completed': ('兌換訂單明細：完成時間', '完成時間'),
 'shop.label_cancelled': ('兌換訂單明細：取消時間', '取消時間'),
 'shop.label_note': ('兌換訂單明細：備註', '備註'),
 'shop.label_status': ('兌換訂單明細：狀態', '狀態'),
 'shop.summary_title': ('兌換訂單明細：內容標題', '訂單內容'),
 'shop.back_to_orders': ('兌換訂單明細：回列表', '回兌換訂單'),
 'shop.back_to_shop': ('兌換訂單明細：回商品頁', '回金幣兌換'),
 'shop.error_authentication_required': ('金幣兌換錯誤：未登入', '請先登入再兌換商品。'),
 'shop.error_not_found': ('金幣兌換錯誤：找不到商品', '找不到這個商品。'),
 'shop.error_unavailable': ('金幣兌換錯誤：商品無法兌換', '這個商品目前無法兌換。'),
 'shop.error_sold_out': ('金幣兌換錯誤：已兌換完畢', '這個商品已兌換完畢。'),
 'shop.error_invalid_quantity': ('金幣兌換錯誤：數量格式', '數量請填 1 至 999 的整數。'),
 'shop.error_quantity_limit': ('金幣兌換錯誤：超過限購', '超過每筆訂單的限購數量。'),
 'shop.error_insufficient_stock': ('金幣兌換錯誤：庫存不足', '庫存不足，請調整數量。'),
 'shop.error_empty_cart': ('金幣兌換錯誤：購物車空', '購物車是空的，請先加入商品。'),
 'shop.error_total_changed': ('金幣兌換錯誤：合計已變', '購物車內容或價格已更新，請確認後重新送出。'),
 'shop.error_insufficient_coins': ('金幣兌換錯誤：金幣不足', '金幣不足，這次沒有扣款；請先儲值。'),
 'shop.error_conflict': ('金幣兌換錯誤：送出衝突', '訂單尚未成立，請重新整理購物車後再試一次。'),
 'shop.error_invalid_note': ('金幣兌換錯誤：備註過長', '備註最多 500 字。'),
 'shop.error_invalid_status': ('金幣兌換錯誤：狀態已變更', '訂單狀態已變更，這次沒有處理。'),
 'shop.tx_order': ('金幣兌換：扣款流水（{order}、{n}）', '金幣兌換：訂單 {order}（{n} 件）'),
 'shop.tx_refund': ('金幣兌換：退款流水（{order}）', '兌換訂單取消退回：訂單 {order}')}


def seed_texts(apps, schema_editor):
    """建立每一則文案的資料列，既有的保留後台內容。"""
    SiteText = apps.get_model("core", "SiteText")
    for key, (description, text) in TEXTS.items():
        SiteText.objects.using(schema_editor.connection.alias).get_or_create(
            key=key, defaults={"description": description, "text": text},
        )
    cache.delete("core.site_texts")
    cache.delete("core.site_configuration")


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0038_chapter_revenue"),
    ]

    operations = [
        migrations.RunPython(seed_texts, migrations.RunPython.noop),
    ]
