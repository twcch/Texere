"""會員相關的畫面路由（namespace: accounts）。

    /login/        登入
    /logout/       登出
    /register/     註冊（依全站設定可能需要邀請碼，或整個關閉）
    /my/account/   會員中心：基本資料、修改密碼、用量與購買紀錄

登入與登出刻意掛在根目錄而不是 /accounts/ 之下：這兩條路徑在關站維護時要放行，
路徑短、寫死在 middleware 的白名單裡也一目了然。
"""
from django.urls import path

from . import (
    avatar_views,
    email_views,
    lifecycle_views,
    recovery_views,
    security_views,
    support_views,
    views,
)

app_name = "accounts"

urlpatterns = [
    path("account-recovery/request/", support_views.recovery_request, name="recovery_request"),
    path("account-recovery/", recovery_views.recovery, name="recovery"),
    path("my/account/recovery/", recovery_views.recovery_setup, name="recovery_setup"),
    path("login/", views.InkLoginView.as_view(), name="login"),
    path("logout/", views.InkLogoutView.as_view(), name="logout"),
    path("register/", views.register, name="register"),
    path("my/account/", views.account, name="account"),
    path("my/account/admin-verify/", security_views.admin_verify, name="admin_verify"),
    path("my/account/devices/", security_views.devices, name="devices"),
    path("my/account/devices/revoke/", security_views.revoke_device, name="revoke_others"),
    path("my/account/devices/<uuid:device_id>/revoke/", security_views.revoke_device, name="revoke_device"),
    path("my/account/birth-date/", views.complete_birth_date, name="complete_birth_date"),
    path("my/account/deactivate/", lifecycle_views.deactivate, name="deactivate"),
    path("my/account/export/", lifecycle_views.export_data, name="export_data"),
    path("my/account/email/send/", email_views.send_verification, name="send_verification"),
    path("my/account/avatar/", avatar_views.avatar, name="avatar"),
    path("account/email/verify/<str:token>/", email_views.verify_email, name="verify_email"),
]
