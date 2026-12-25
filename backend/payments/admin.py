"""付款訂單的後台：唯讀的對帳依據。

訂單狀態只由綠界的已驗證通知與對帳查詢推進，後台不能改——改得動的訂單就不能拿來對帳。
唯一的操作是「向綠界查詢付款狀態」：它跟訂單頁的自動查詢走同一條路（驗章、冪等、
照訂單快照入帳），只是由 staff 手動觸發，適合處理通知沒送到的單。

「已付款・待人工處理」的單代表**收了錢卻沒有入帳**（同一個限購禮包付了兩次、金額不符），
請到綠界廠商後台辦理退款，並在這裡依原因代碼追查。
"""
import time

from django.contrib import admin, messages

from accounts.admin import ReadOnlyLedgerAdmin

from . import ecpay
from .models import PaymentOrder
from .services import (
    QUERY_GLOBAL_INTERVAL_SECONDS,
    PaymentRetryLater,
    query_blocked,
    reconcile_order,
)

# 一次動作最多查幾筆：逐筆之間要等全站查詢間隔，查太多張會讓這個後台請求卡很久。
# 大量補查請用 reconcile_payment_orders 指令。
ADMIN_QUERY_LIMIT = 10


@admin.register(PaymentOrder)
class PaymentOrderAdmin(ReadOnlyLedgerAdmin):
    """付款訂單：唯讀，附一個向綠界查詢的動作。"""

    actions = ("query_ecpay",)
    list_display = (
        "merchant_trade_no",
        "created_at",
        "user",
        "kind",
        "support_pack_name",
        "amount_twd",
        "credits",
        "status",
        "failure_code",
        "environment",
        "paid_at",
    )
    list_filter = ("kind", "status", "environment", "simulate_paid", "created_at")
    search_fields = (
        "merchant_trade_no",
        "ecpay_trade_no",
        "user__username",
        "user__pen_name",
        "support_pack__code",
        "support_pack_name",
    )
    search_help_text = "搜尋本站／綠界交易編號、會員帳號、筆名、禮包編號或訂單上的禮包名稱。"
    date_hierarchy = "created_at"
    list_select_related = ("user", "support_pack")
    ordering = ("-created_at", "-pk")
    list_per_page = 50
    readonly_fields = (
        "merchant_trade_no",
        "user",
        "kind",
        "support_pack",
        "support_pack_name",
        "credits",
        "amount_twd",
        "environment",
        "merchant_id",
        "status",
        "failure_code",
        "ecpay_trade_no",
        "payment_type",
        "payment_date",
        "rtn_code",
        "rtn_msg",
        "simulate_paid",
        "payment_info",
        "purchase",
        "created_at",
        "updated_at",
        "paid_at",
        "last_queried_at",
    )
    fieldsets = (
        ("訂單識別", {
            "fields": ("merchant_trade_no", "user", "kind", "support_pack", "support_pack_name", "created_at"),
        }),
        ("付款與入帳狀態", {
            "fields": (
                "status", "failure_code", "amount_twd", "credits", "purchase", "paid_at",
            ),
        }),
        ("金流資料", {
            "fields": ("ecpay_trade_no", "payment_type", "payment_date", "rtn_code", "rtn_msg", "payment_info"),
        }),
        ("環境與查詢紀錄", {
            "fields": ("environment", "merchant_id", "simulate_paid", "updated_at", "last_queried_at"),
            "classes": ("collapse",),
        }),
    )

    def has_query_permission(self, request):
        """查詢可能觸發入帳，要有訂單的「修改」權限（即使畫面上沒有可改的欄位）。"""
        return request.user.has_perm("payments.change_paymentorder")

    @admin.action(description="向綠界查詢付款狀態", permissions=["query"])
    def query_ecpay(self, request, queryset):
        """逐筆查詢勾選的訂單（最多 ADMIN_QUERY_LIMIT 筆）；已經定案的單直接略過。

        每一筆之間等滿全站查詢間隔：綠界對查太快的處罰是整台伺服器封鎖 30 分鐘。
        被限流就立刻停手。
        """
        if not ecpay.is_enabled():
            self.message_user(request, "目前沒有啟用綠界金流，無法查詢。", messages.ERROR)
            return
        config = ecpay.EcpayConfig.from_settings()
        results = {"paid": 0, "unchanged": 0, "skipped": 0, "errors": 0}
        open_orders = [order for order in queryset.select_related("user") if order.is_open]
        results["skipped"] = queryset.count() - len(open_orders)
        overflow = max(0, len(open_orders) - ADMIN_QUERY_LIMIT)
        for index, order in enumerate(open_orders[:ADMIN_QUERY_LIMIT]):
            if index and not query_blocked():   # 暫停期內一張都不會送出，不必逐筆空等
                time.sleep(QUERY_GLOBAL_INTERVAL_SECONDS + 0.2)
            try:
                outcome = reconcile_order(order, config=config, force=True)
            except ecpay.EcpayError as exc:
                results["errors"] += 1
                if exc.code == "rate_limited":
                    break
                continue
            except PaymentRetryLater:
                results["errors"] += 1
                continue
            if outcome is None:
                results["skipped"] += 1
            elif outcome.credited:
                results["paid"] += 1
            else:
                results["unchanged"] += 1
        note = f"超過 {ADMIN_QUERY_LIMIT} 筆的 {overflow} 筆這次沒有查，請分批或用 reconcile_payment_orders 指令。" if overflow else ""
        self.message_user(
            request,
            f"查詢完成：入帳 {results['paid']} 筆、狀態未變 {results['unchanged']} 筆、"
            f"略過 {results['skipped']} 筆（已定案、限流暫停中或與目前特店不符）、失敗 {results['errors']} 筆。{note}",
            messages.SUCCESS if not (results["errors"] or overflow) else messages.WARNING,
        )
