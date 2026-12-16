"""payments：贊助禮包的金流（綠界 ECPay 全方位金流）。

入帳規則仍然只有一個入口——accounts.services.purchase_support_pack；
這個 app 只負責「確定錢真的收到了」：建立訂單、驗證綠界的通知、主動查詢對帳，
確認之後才帶著訂單條款去呼叫入帳服務。
"""
from django.apps import AppConfig


class PaymentsConfig(AppConfig):
    """後台選單裡顯示為「金流」。"""

    default_auto_field = "django.db.models.BigAutoField"
    name = "payments"
    verbose_name = "金流"
