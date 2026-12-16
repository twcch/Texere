"""參考範文：作者貼上的文風範例，只供該作品的章節生成與擴寫參考。

範文不是正文、不公開、不進 SEO，也不是改變模型輸出格式的指令；
它的用途只有一個——讓模型在寫這本書時，有「作者期待的文字長什麼樣」可以學。
"""
import hashlib

from django.db import models

# 長度一律以 len() 計（含空白與換行），與其他原生表單的長文欄位同一算法。
MAX_SAMPLE_TITLE_CHARS = 80
MAX_SAMPLE_FOCUS_CHARS = 200
# 啟用中的範文合計上限：送給模型的範文內容合計不超過它，提示長度與站方的輸入成本由它決定。
SAMPLE_CONTEXT_LIMIT = 15_000
# 單篇上限等於合計額度：一篇整章長度的範文可以用滿整份額度，提示並不會因此變長。
MAX_SAMPLE_CHARS = SAMPLE_CONTEXT_LIMIT


def sample_fingerprint(text: str) -> str:
    """範文內容的 SHA-256；同一本書不收兩篇一樣的範文，重送也不會重複建立。"""
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


class StyleSample(models.Model):
    """一本書的一篇參考範文。啟用中的範文才會送進章節生成。"""

    book = models.ForeignKey(
        "books.Book", verbose_name="作品", on_delete=models.CASCADE, related_name="style_samples",
    )
    title = models.CharField("出處或標題", max_length=MAX_SAMPLE_TITLE_CHARS, blank=True)
    focus = models.CharField("想學的重點", max_length=MAX_SAMPLE_FOCUS_CHARS, blank=True)
    content = models.TextField("範文內容")
    is_active = models.BooleanField("帶入章節生成", default=True, db_default=True)
    fingerprint = models.CharField("內容指紋", max_length=64, editable=False)
    created_at = models.DateTimeField("建立時間", auto_now_add=True)
    updated_at = models.DateTimeField("更新時間", auto_now=True)

    class Meta:
        verbose_name = "參考範文"
        verbose_name_plural = "參考範文"
        ordering = ["pk"]
        constraints = [
            models.UniqueConstraint(fields=["book", "fingerprint"], name="uniq_style_sample_content"),
        ]

    def __str__(self):
        """後台清單上帶書名，範文沒有標題時只寫「範文」。"""
        return f"{self.book.title}・{self.title or '範文'}"

    def save(self, *args, **kwargs):
        """每次儲存都以目前內容重算指紋；``bulk_create`` 不走這裡，呼叫端要自己帶。"""
        self.fingerprint = sample_fingerprint(self.content)
        update_fields = kwargs.get("update_fields")
        if update_fields is not None and "content" in update_fields:
            kwargs["update_fields"] = {*update_fields, "fingerprint"}
        return super().save(*args, **kwargs)


class GenreStyleSample(models.Model):
    """營運端替一個分類準備的預設範文。

    只在作品本身沒有任何啟用中的範文時才送進章節生成與擴寫（作者的範文永遠優先）；
    由後台維護，篇數與長度上限沿用作品範文的同一組常數（見 books.samples）。
    """

    genre = models.ForeignKey(
        "books.Genre", verbose_name="分類", on_delete=models.CASCADE, related_name="style_samples",
    )
    title = models.CharField("出處或標題", max_length=MAX_SAMPLE_TITLE_CHARS, blank=True)
    focus = models.CharField("想學的重點", max_length=MAX_SAMPLE_FOCUS_CHARS, blank=True)
    content = models.TextField("範文內容")
    is_active = models.BooleanField("帶入章節生成", default=True, db_default=True)
    created_at = models.DateTimeField("建立時間", auto_now_add=True)
    updated_at = models.DateTimeField("更新時間", auto_now=True)

    class Meta:
        verbose_name = "分類預設範文"
        verbose_name_plural = "分類預設範文"
        ordering = ["pk"]

    def __str__(self):
        return f"{self.genre.name}・{self.title or '範文'}"
