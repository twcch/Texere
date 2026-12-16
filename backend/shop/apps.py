"""此功能與資料表已移除；應用僅保留舊遷移圖的相容性。"""
from django.apps import AppConfig


class ShopConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "shop"
    # 保留應用標籤供舊資料庫載入完整遷移圖，不再註冊模型或功能。
    verbose_name = "已移除的金幣兌換（僅遷移）"
