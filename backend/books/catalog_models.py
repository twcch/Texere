"""作品標籤與作品關聯；標籤名稱使用相同正規化作唯一識別。"""
import unicodedata

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models

MAX_BOOK_TAGS = 10
MAX_TAG_CHARS = 20


class DiscoveryPreference(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    enabled = models.BooleanField(default=True)
    genres = models.ManyToManyField("books.Genre", blank=True)


def normalize_tag_name(value):
    """全形與大小寫共用名稱；超長或控制字元明確拒絕，不截斷。"""
    name = unicodedata.normalize("NFKC", str(value)).strip().casefold()
    if not name or len(name) > MAX_TAG_CHARS or "," in name or any(
        unicodedata.category(char).startswith("C") for char in name
    ):
        raise ValidationError("每個標籤須為 1 至 20 字，且不能包含逗號或控制字元。")
    return name


class BookTag(models.Model):
    name = models.CharField("標籤名稱", max_length=MAX_TAG_CHARS, unique=True)

    class Meta:
        app_label = "books"
        ordering = ["name", "pk"]
        verbose_name = "作品標籤"
        verbose_name_plural = "作品標籤"

    def clean(self):
        super().clean()
        self.name = normalize_tag_name(self.name)

    def save(self, *args, **kwargs):
        self.name = normalize_tag_name(self.name)
        return super().save(*args, **kwargs)

    def __str__(self):
        return self.name


class BookTagLink(models.Model):
    book = models.ForeignKey("books.Book", on_delete=models.CASCADE, related_name="tag_links", verbose_name="作品")
    tag = models.ForeignKey(BookTag, on_delete=models.PROTECT, related_name="book_links", verbose_name="標籤")

    class Meta:
        app_label = "books"
        ordering = ["tag__name", "pk"]
        constraints = [models.UniqueConstraint(fields=["book", "tag"], name="unique_book_tag_link")]
        verbose_name = "作品標籤關聯"
        verbose_name_plural = "作品標籤關聯"
