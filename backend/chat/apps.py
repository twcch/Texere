"""chat：右下角的 AI 對話視窗。

一則對話就是一段獨立的記憶邊界；會員可以另外帶一本自己的作品進來討論。
"""
from django.apps import AppConfig


class ChatConfig(AppConfig):
    """後台選單裡顯示為「AI 對話」。"""

    default_auto_field = "django.db.models.BigAutoField"
    name = "chat"
    verbose_name = "AI 對話"
