"""core：全站設定、可編輯文案與系統提示詞。

這個 app 不管任何業務資料，只提供「整站共用的旋鈕」——後台一改，
所有頁面與所有生成立刻跟著變。
"""
from django.apps import AppConfig


class CoreConfig(AppConfig):
    """後台選單裡顯示為「網站設定」。"""

    default_auto_field = "django.db.models.BigAutoField"
    name = "core"
    verbose_name = "網站設定"

    def ready(self):
        from . import checks  # noqa: F401  # 登錄 check --deploy 的專案檢查
