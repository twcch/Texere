"""金流的路由（namespace: payments）。

    /my/payment-orders/<編號>/       訂單狀態頁（本人）
    /payments/ecpay/notifications/   綠界付款結果通知（ReturnURL，伺服器對伺服器）
    /payments/ecpay/results/         付款後由綠界導回（OrderResultURL，瀏覽器跨站 POST）
    /payments/ecpay/payment-info/    ATM／超商代碼取號結果（PaymentInfoURL）

綠界的三條回呼掛在 /payments/ecpay/ 底下：關站維護時整段放行（錢已經收了，
不能因為維護就不入帳），也方便在反向代理或防火牆上針對這一段設規則。
"""
from django.urls import path

from . import views

app_name = "payments"

urlpatterns = [
    path("my/return-task/", views.return_task, name="return_task"),
    path("my/payment-orders/<str:merchant_trade_no>/", views.order_detail, name="order"),
    path("payments/ecpay/notifications/", views.ecpay_notification, name="ecpay_notification"),
    path("payments/ecpay/results/", views.ecpay_result, name="ecpay_result"),
    path("payments/ecpay/payment-info/", views.ecpay_payment_info, name="ecpay_payment_info"),
]
