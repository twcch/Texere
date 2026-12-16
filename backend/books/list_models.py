"""讀者自訂書單；可公開分享，品項的可見性每次重新檢查。"""
from django.conf import settings
from django.db import models


class ReadingList(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="reading_lists")
    title = models.CharField("書單名稱", max_length=80)
    description = models.TextField("說明", blank=True, max_length=500)
    is_public = models.BooleanField("公開分享", default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        app_label = "books"
        verbose_name = "讀者書單"
        verbose_name_plural = "讀者書單"
        ordering = ["-updated_at", "-pk"]


class ReadingListItem(models.Model):
    reading_list = models.ForeignKey(ReadingList, on_delete=models.CASCADE, related_name="items")
    book = models.ForeignKey("books.Book", on_delete=models.CASCADE, related_name="reading_list_items")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        app_label = "books"
        verbose_name = "書單作品"
        verbose_name_plural = "書單作品"
        ordering = ["-created_at", "-pk"]
        constraints = [models.UniqueConstraint(fields=["reading_list", "book"], name="unique_reading_list_book")]
