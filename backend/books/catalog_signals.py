"""目錄相關模型的寫入訊號：任何 save／delete 都讓首頁集合的快照版本 +1。

QuerySet.update()／bulk_create() 不會發訊號，所以發布章節與標籤整批替換
另外在服務層明確呼叫 bump_catalog_version()。收藏只影響過已移除的排行榜，不在此列。
"""
from django.apps import apps
from django.conf import settings
from django.db.models.signals import post_delete, post_save

from .catalog_cache import bump_catalog_version

CATALOG_MODELS = (
    "books.Book", "books.Chapter", "books.BookTagLink", "books.Genre",
)


def _bump(sender, using, update_fields=None, **kwargs):
    # 首頁快照只看作者是否啟用。登入會寫 last_login，若也算目錄異動，有人登入時快取就等於沒有。
    if update_fields is not None and sender._meta.label == settings.AUTH_USER_MODEL and "is_active" not in update_fields:
        return
    bump_catalog_version(using=using)


def connect():
    for label in (*CATALOG_MODELS, settings.AUTH_USER_MODEL):
        model = apps.get_model(label)
        post_save.connect(_bump, sender=model, dispatch_uid=f"catalog-cache-save-{label}", weak=False)
        post_delete.connect(_bump, sender=model, dispatch_uid=f"catalog-cache-delete-{label}", weak=False)
