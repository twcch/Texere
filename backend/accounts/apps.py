"""accounts：會員、永久 credits、贊助禮包、購買限制與邀請碼。

貫穿這個 app 的一條原則：**已入帳的 credits 永久有效**，不因商品下架、
設定變更或時間經過而失效；帳務紀錄則一律不可竄改。
"""
from django.apps import AppConfig


class AccountsConfig(AppConfig):
    """後台選單裡顯示為「會員與計費」。"""

    default_auto_field = "django.db.models.BigAutoField"
    name = "accounts"
    verbose_name = "會員與計費"

    def ready(self):
        from . import security  # noqa: F401
