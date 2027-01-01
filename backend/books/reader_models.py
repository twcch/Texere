"""讀者收藏與會員續讀。只存章節識別與位置，不存正文或網址。"""
from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models, router, transaction


class BookBookmark(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="book_bookmarks")
    book = models.ForeignKey("books.Book", on_delete=models.CASCADE, related_name="reader_bookmarks")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        app_label = "books"
        ordering = ["-created_at", "-pk"]
        constraints = [models.UniqueConstraint(fields=["user", "book"], name="unique_reader_bookmark")]
        verbose_name = "讀者收藏"
        verbose_name_plural = "讀者收藏"

    def save(self, *args, **kwargs):
        """收藏寫入維持既有原子範圍，失敗時不留下半套紀錄。"""
        using = kwargs.get("using") or (args[2] if len(args) > 2 else None) or router.db_for_write(type(self), instance=self)
        with transaction.atomic(using=using, savepoint=False):
            return super().save(*args, **kwargs)


class ReadingProgress(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="reading_progresses")
    book = models.ForeignKey("books.Book", on_delete=models.CASCADE, related_name="reading_progresses")
    chapter = models.ForeignKey(
        "books.Chapter", on_delete=models.SET_NULL, null=True, related_name="reading_progresses",
    )
    ratio = models.FloatField(default=0, validators=[MinValueValidator(0), MaxValueValidator(1)])
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        app_label = "books"
        ordering = ["-updated_at", "-pk"]
        constraints = [
            models.UniqueConstraint(fields=["user", "book"], name="unique_reader_progress"),
            models.CheckConstraint(condition=models.Q(ratio__gte=0, ratio__lte=1), name="reader_progress_ratio_range"),
        ]
        verbose_name = "會員閱讀進度"
        verbose_name_plural = "會員閱讀進度"


class ReadingActivity(models.Model):
    """每人每天每章一次。不記正文、精確時間、裝置或造訪次數。"""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="reading_activity")
    day = models.DateField()
    chapter = models.ForeignKey("books.Chapter", on_delete=models.CASCADE, related_name="reading_activity")

    class Meta:
        app_label = "books"
        constraints = [models.UniqueConstraint(fields=["user", "day", "chapter"], name="daily_reader_chapter")]
        verbose_name = "每日閱讀紀錄"
        verbose_name_plural = "每日閱讀紀錄"
