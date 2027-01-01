"""風控僅限管理員，明細和日報一律唯讀。"""
from django.contrib import admin
from django.utils.html import format_html, format_html_join

from .models import DailyReport, ModelGuard, Policy, ProviderUse, money


class _RestrictedAdmin(admin.ModelAdmin):
    def has_module_permission(self, request):
        return request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    has_add_permission = has_change_permission = has_view_permission

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Policy)
class PolicyAdmin(_RestrictedAdmin):
    list_display = ("__str__", "daily_usd", "daily_calls", "failure_limit", "cooldown_minutes", "low_balance_usd")

    def has_add_permission(self, request):
        return request.user.is_superuser and not Policy.objects.exists()


@admin.register(ModelGuard)
class ModelGuardAdmin(_RestrictedAdmin):
    list_display = ("model_ref", "reserve_usd", "disabled", "overspent", "failures", "paused_until")
    search_fields = ("model_ref",)
    list_filter = ("disabled", "overspent")
    actions = ("resume",)

    def get_readonly_fields(self, request, obj=None):
        return ("model_ref", "overspent", "failures", "paused_until") if obj else ()

    def save_model(self, request, obj, form, change):
        if change:
            obj.save(update_fields=["reserve_usd", "disabled"])
        else:
            super().save_model(request, obj, form, change)

    @admin.action(description="已核對供應商及保留額，解除自動暫停與超額鎖定", permissions=["change"])
    def resume(self, request, queryset):
        for guard in queryset:
            guard.failures, guard.paused_until, guard.overspent = 0, None, False
            guard.save(update_fields=["failures", "paused_until", "overspent"])
            self.log_change(request, guard, "解除自動暫停與超額鎖定，手動停用維持原狀。")


class _ReadOnlyAdmin(_RestrictedAdmin):
    def has_change_permission(self, request, obj=None):
        return False

    has_add_permission = has_change_permission


@admin.register(ProviderUse)
class ProviderUseAdmin(_ReadOnlyAdmin):
    list_display = ("pk", "started_at", "user_id", "model_ref", "state", "held", "actual", "credits")
    fields = ("day", "started_at", "finished_at", "model_ref", "state", "held", "actual", "credits", "credit_twd", "usd_twd")
    readonly_fields = ("held", "actual")
    list_filter = ("state", "day")
    search_fields = ("model_ref", "=user__id")
    ordering = ("-pk",)
    show_full_result_count = False

    @admin.display(description="保留 USD")
    def held(self, use):
        return money(use.reserved)

    @admin.display(description="實際 USD")
    def actual(self, use):
        return money(use.cost)


@admin.register(DailyReport)
class DailyReportAdmin(_ReadOnlyAdmin):
    list_display = ("day", "exposure_usd", "revenue", "updated_at", "checked_at", "mismatches")
    fields = ("day", "exposure_usd", "updated_at", "checked_at", "mismatches", "revenue", "balance", "warnings", "table")
    readonly_fields = ("exposure_usd", "revenue", "balance", "warnings", "table")
    ordering = ("-day",)

    @admin.display(description="已占用 USD")
    def exposure_usd(self, row):
        return money(row.exposure)

    @admin.display(description="正式收款 NT$")
    def revenue(self, row):
        return row.snapshot.get("paid_twd")

    @admin.display(description="供應商帳戶餘額 USD")
    def balance(self, row):
        return row.snapshot.get("balance_usd")

    @admin.display(description="警示")
    def warnings(self, row):
        return "、".join(row.snapshot.get("alerts", {}).values()) or None

    @admin.display(description="模型明細")
    def table(self, row):
        models = row.snapshot.get("models")
        if not models:
            return "尚無模型統計"
        keys = ("model_ref", "calls", "unknown", "actual_usd", "pending_usd", "credits", "estimated_twd", "estimated_margin_twd")
        values = format_html_join(
            "", "<tr>" + "<td>{}</td>" * len(keys) + "</tr>",
            (tuple(item[k] if item.get(k) is not None else "—" for k in keys) for item in models),
        )
        return format_html(
            "<table><thead><tr><th>模型</th><th>次數</th><th>成本未回報</th><th>已回報 USD</th>"
            "<th>保留 USD</th><th>已知實扣點數</th><th>估算收入 NT$</th><th>估算毛利 NT$</th>"
            "</tr></thead><tbody>{}</tbody></table>"
            "<p>依當時點數估值及匯率試算，未扣其他費用。未取得完整資料時顯示 —。</p>", values,
        )
