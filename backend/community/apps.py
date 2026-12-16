from django.apps import AppConfig


class CommunityConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "community"
    # 保留應用標籤供舊資料庫載入完整遷移圖，不再註冊模型或功能。
    verbose_name = "已移除的社群（僅遷移）"
