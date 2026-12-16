"""audit：活動稽核與 AI 呼叫記錄鏈。

兩張表分工相反：ActivityLog 只留脈絡不留內容，AiCallLog 留完整原文。
兩者以同一個 request_id 串起來，後台可以互相跳轉。
"""
from django.apps import AppConfig


class AuditConfig(AppConfig):
    """後台選單裡顯示為「活動與稽核」。"""

    default_auto_field = "django.db.models.BigAutoField"
    name = "audit"
    verbose_name = "活動與稽核"
