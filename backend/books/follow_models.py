"""作者追蹤及作品更新查閱時間；不儲存章節正文或私人會員資料。"""
from django.conf import settings
from django.db import models


class AuthorFollow(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="author_follows")
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="followers")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        app_label = "books"
        ordering = ["-created_at", "-pk"]
        constraints = [
            models.UniqueConstraint(fields=["user", "author"], name="unique_author_follow"),
            models.CheckConstraint(condition=~models.Q(user=models.F("author")), name="author_follow_not_self"),
        ]
        verbose_name = "作者追蹤"
        verbose_name_plural = "作者追蹤"


class BookUpdateSeen(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="book_updates_seen")
    book = models.ForeignKey("books.Book", on_delete=models.CASCADE, related_name="update_seen_records")
    checked_at = models.DateTimeField()

    class Meta:
        app_label = "books"
        constraints = [models.UniqueConstraint(fields=["user", "book"], name="unique_book_update_seen")]
        verbose_name = "作品更新查閱紀錄"
        verbose_name_plural = "作品更新查閱紀錄"
