"""books：站上的創作核心。

作品、章節、角色、物件的資料與畫面，加上呼叫 OpenRouter 生成內容的服務層。
"""
from django.apps import AppConfig


class BooksConfig(AppConfig):
    """後台選單裡顯示為「內容營運」。"""

    default_auto_field = "django.db.models.BigAutoField"
    name = "books"
    verbose_name = "作品與生成"

    def ready(self):
        from . import catalog_signals

        catalog_signals.connect()
