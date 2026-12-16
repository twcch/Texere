"""後台可設定的 AdSense 參數；官方代碼只經解析器提取，不直接渲染。"""
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models import Q

from .parser import parse_site_code, parse_unit_code


class AdSenseConfiguration(models.Model):
    enabled = models.BooleanField("啟用廣告", default=False, help_text="開啟後仍只會在允許的頁面及已啟用版位顯示廣告；停用時可保留代碼。")
    site_code = models.TextField("AdSense 網站代碼", blank=True, help_text="貼上 Google 提供的 adsbygoogle.js 官方網站代碼或 google-adsense-account 中繼標記；不接受其他 HTML 或 JavaScript。")
    publisher_id = models.CharField("發布者 ID", max_length=23, blank=True, editable=False, help_text="從官方網站代碼提取 ca-pub- 加 16 位數字；此欄不能手動修改。")
    updated_at = models.DateTimeField("更新時間", auto_now=True)

    class Meta:
        verbose_name = "AdSense 全站設定"
        verbose_name_plural = "AdSense 全站設定"
        constraints = [models.CheckConstraint(condition=Q(pk=1), name="advertising_single_configuration")]

    @classmethod
    def get(cls):
        return cls.objects.filter(pk=1).first()

    def clean(self):
        super().clean()
        if self.pk not in (None, 1):
            raise ValidationError("AdSense 全站設定只能有一筆。")
        try:
            publisher = parse_site_code(self.site_code)
        except ValidationError as error:
            raise ValidationError({"site_code": error.messages}) from error
        self.publisher_id = publisher
        if self.enabled and not publisher:
            raise ValidationError({"site_code": "啟用前請貼上有效的 Google AdSense 網站代碼。"})
        if publisher:
            for placement in AdPlacement.objects.exclude(code="").only("name", "code"):
                if not placement.code.strip():
                    continue
                try:
                    unit = parse_unit_code(placement.code)
                except ValidationError as error:
                    raise ValidationError({"site_code": f"「{placement.name}」的廣告代碼無效，請先修正版位代碼。"}) from error
                if unit["client"] != publisher:
                    raise ValidationError({"site_code": f"發布者 ID 與「{placement.name}」的廣告單元不一致，請先清除或更新該版位代碼。"})

    def save(self, *args, **kwargs):
        self.pk = 1
        update_fields = kwargs.get("update_fields")
        if update_fields is not None:
            update_fields = set(update_fields)
            if not update_fields:
                return
        with transaction.atomic():
            stored = type(self).objects.select_for_update().filter(pk=1).first()
            if stored is not None and update_fields is not None:
                for name in ("enabled", "site_code"):
                    if name not in update_fields:
                        setattr(self, name, getattr(stored, name))
            self.full_clean()
            if update_fields is not None:
                kwargs["update_fields"] = update_fields | {"publisher_id"}
            return super().save(*args, **kwargs)

    def __str__(self):
        return "Google AdSense 全站設定"


class AdPlacement(models.Model):
    class Slot(models.TextChoices):
        HOME_BANNER = "home_banner", "首頁橫幅"
        HOME_SIDEBAR = "home_sidebar", "首頁側欄"
        HOME_FEED = "home_feed", "首頁作品列表之間"
        SHELF_BANNER = "shelf_banner", "作品探索橫幅"
        SHELF_FOOTER = "shelf_footer", "作品探索列表底部"
        READER_SIDEBAR = "reader_sidebar", "閱讀頁側欄"
        READER_END = "reader_end", "閱讀章節結尾"

    slot = models.CharField("固定版位", max_length=32, unique=True, choices=Slot, editable=False, help_text="系統預先建立的版位識別字；不能新增、刪除或改成其他版位。")
    name = models.CharField("版位名稱", max_length=100, help_text="供後台辨識使用；不會改變版位在頁面中的位置。")
    enabled = models.BooleanField("啟用版位", default=False, help_text="需有有效廣告單元代碼，且至少開啟一種裝置；全站廣告停用時不會顯示。")
    show_desktop = models.BooleanField("桌面顯示", default=True, help_text="是否在桌面寬度顯示此版位。")
    show_mobile = models.BooleanField("手機顯示", default=True, help_text="是否在手機寬度顯示此版位；切換裝置仍只初始化可見版位。")
    code = models.TextField("官方廣告單元代碼", blank=True, help_text="貼上 AdSense 提供的廣告單元代碼（ins.adsbygoogle 與標準 push 腳本）；只接受 Google 官方參數，不會直接執行貼上的原始碼。")
    updated_at = models.DateTimeField("更新時間", auto_now=True)

    class Meta:
        ordering = ["pk"]
        verbose_name = "AdSense 廣告版位"
        verbose_name_plural = "AdSense 廣告版位"

    def clean(self):
        super().clean()
        if self.slot not in self.Slot.values:
            raise ValidationError({"slot": "請使用系統預先建立的固定廣告版位。"})
        if self.pk:
            original_slot = type(self).objects.filter(pk=self.pk).values_list("slot", flat=True).first()
            if original_slot is not None and original_slot != self.slot:
                raise ValidationError({"slot": "固定廣告版位不能修改。"})
        try:
            unit = parse_unit_code(self.code)
        except ValidationError as error:
            raise ValidationError({"code": error.messages}) from error
        if self.enabled and unit is None:
            raise ValidationError({"code": "啟用版位前請貼上有效的 Google AdSense 廣告單元代碼。"})
        if self.enabled and not (self.show_desktop or self.show_mobile):
            raise ValidationError({"show_desktop": "啟用版位時，桌面與手機至少需開啟一種。"})
        if unit is not None:
            config = AdSenseConfiguration.get()
            if config is None or not config.publisher_id:
                raise ValidationError({"code": "請先在 AdSense 全站設定貼上有效的網站代碼，再設定廣告單元。"})
            if unit["client"] != config.publisher_id:
                raise ValidationError({"code": "此廣告單元的發布者 ID 與 AdSense 全站設定不一致。"})

    def save(self, *args, **kwargs):
        update_fields = kwargs.get("update_fields")
        if update_fields is not None:
            update_fields = set(update_fields)
            if not update_fields:
                return
        with transaction.atomic():
            AdSenseConfiguration.objects.select_for_update().filter(pk=1).first()
            if self.pk and update_fields is not None:
                stored = type(self).objects.select_for_update().filter(pk=self.pk).first()
                if stored is not None:
                    for name in ("slot", "name", "enabled", "show_desktop", "show_mobile", "code"):
                        if name not in update_fields:
                            setattr(self, name, getattr(stored, name))
            self.full_clean()
            return super().save(*args, **kwargs)

    def __str__(self):
        return self.name
