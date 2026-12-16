from django.contrib import admin, messages
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html, format_html_join

from .forms import AdPlacementForm, AdSenseConfigurationForm
from .models import AdPlacement, AdSenseConfiguration
from .parser import parse_site_code, parse_unit_code


class AdPreviewMixin:
    def get_readonly_fields(self, request, obj=None):
        return [*super().get_readonly_fields(request, obj), "preview_links"]

    def get_fieldsets(self, request, obj=None):
        fieldsets = list(super().get_fieldsets(request, obj))
        if request.user.has_perm("advertising.view_adplacement"):
            fieldsets.append(("版位配置示意", {"fields": ["preview_links"]}))
        return fieldsets

    @admin.display(description="版位示意連結")
    def preview_links(self, obj):
        links = format_html_join(" · ", '<a href="{}?ad_preview=1">{}</a>', (
            (reverse("books:home"), "首頁"),
            (reverse("books:shelf"), "公開書櫃"),
        ))
        return format_html("{}<p>僅顯示版位布局示意，不送出真實 Google 廣告請求。閱讀版位請在可公開閱讀的免費章節網址加上 ?ad_preview=1。</p>", links)


@admin.register(AdSenseConfiguration)
class AdSenseConfigurationAdmin(AdPreviewMixin, admin.ModelAdmin):
    form = AdSenseConfigurationForm
    list_display = ["__str__", "enabled", "publisher_id", "updated_at"]
    readonly_fields = ["publisher_id", "code_summary", "updated_at"]
    fieldsets = [
        ("全站開關", {"fields": ["enabled", "publisher_id", "updated_at"]}),
        ("官方網站代碼", {"fields": ["site_code", "code_summary"], "description": "僅提取官方發布者 ID；不執行原始代碼。廣告單元需另在固定版位設定。"}),
    ]
    actions = None

    def has_add_permission(self, request):
        return not AdSenseConfiguration.objects.exists() and super().has_add_permission(request)

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description="代碼摘要")
    def code_summary(self, obj):
        if not obj or not obj.site_code.strip():
            return "尚未設定官方網站代碼。"
        try:
            publisher = parse_site_code(obj.site_code)
        except ValidationError:
            return "代碼無效；請重新貼上 Google 官方網站代碼。"
        return f"已驗證官方網站代碼 · {publisher}（不執行預覽）"


@admin.register(AdPlacement)
class AdPlacementAdmin(AdPreviewMixin, admin.ModelAdmin):
    form = AdPlacementForm
    list_display = ["placement_slot", "name", "enabled", "show_desktop", "show_mobile", "parsed_client", "parsed_ad_slot", "updated_at"]
    list_filter = ["enabled", "show_desktop", "show_mobile"]
    search_fields = ["name", "slot"]
    readonly_fields = ["slot", "parsed_client", "parsed_ad_slot", "code_summary", "updated_at"]
    fieldsets = [
        ("固定版位", {"fields": ["slot", "name", "enabled", ("show_desktop", "show_mobile")]}),
        ("官方廣告單元", {"fields": ["code", "parsed_client", "parsed_ad_slot", "code_summary", "updated_at"]}),
    ]
    actions = ["disable_selected"]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description="固定版位", ordering="slot")
    def placement_slot(self, obj):
        return obj.get_slot_display()

    @staticmethod
    def _unit(obj):
        if obj is None:
            return None
        try:
            return parse_unit_code(obj.code)
        except ValidationError:
            return None

    @admin.display(description="發布者 ID")
    def parsed_client(self, obj):
        unit = self._unit(obj)
        return unit["client"] if unit else "—"

    @admin.display(description="廣告單元 ID")
    def parsed_ad_slot(self, obj):
        unit = self._unit(obj)
        return unit["ad_slot"] if unit else "—"

    @admin.display(description="代碼摘要")
    def code_summary(self, obj):
        unit = self._unit(obj)
        if unit is None:
            return "尚未設定有效的官方廣告單元代碼。"
        attributes = dict(unit["attributes"])
        format_name = attributes.get("data-ad-format", "固定尺寸")
        return f"已驗證 · {unit['client']} · 單元 {unit['ad_slot']} · {format_name}（不執行預覽）"

    @admin.action(description="停用所選廣告版位", permissions=["change"])
    def disable_selected(self, request, queryset):
        count = queryset.update(enabled=False, updated_at=timezone.now())
        self.message_user(request, f"已停用 {count} 個廣告版位。", messages.SUCCESS)
