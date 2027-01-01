"""依首頁快照的內容失效。標籤只用於即時查詢的公開書櫃，不影響首頁的排序和分類計數。

QuerySet.update() 不發訊號，所以發布章節另外在服務層明確呼叫 bump_catalog_version()。
"""
from django.apps import apps
from django.conf import settings
from django.db.models.signals import post_delete, post_save

from .catalog_cache import bump_catalog_version

CATALOG_MODELS = (
    "books.Book", "books.Chapter", "books.Genre",
)
CHAPTER_CATALOG_FIELDS = {"book", "book_id", "published_at", "published_word_count"}


def _bump(sender, using, instance, signal, created=False, update_fields=None, **kwargs):
    # 首頁快照只看作者是否啟用。登入會寫 last_login，若也算目錄異動，有人登入時快取就等於沒有。
    if update_fields is not None and sender._meta.label == settings.AUTH_USER_MODEL and "is_active" not in update_fields:
        return
    if sender._meta.label == "books.Chapter" and signal is post_save:
        # 草稿不影響已發布時間與字數。搬移章節、刪除章節或直接匯入發布版仍須失效。
        if created and instance.published_at is None:
            return
        if update_fields is not None and CHAPTER_CATALOG_FIELDS.isdisjoint(update_fields):
            return
    bump_catalog_version(using=using)


def connect():
    for label in (*CATALOG_MODELS, settings.AUTH_USER_MODEL):
        model = apps.get_model(label)
        post_save.connect(_bump, sender=model, dispatch_uid=f"catalog-cache-save-{label}", weak=False)
        post_delete.connect(_bump, sender=model, dispatch_uid=f"catalog-cache-delete-{label}", weak=False)
