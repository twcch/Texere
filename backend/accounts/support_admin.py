"""申請原文唯讀，受理狀態以明確 action 及同交易稽核推進。"""
from django.contrib import admin, messages
from django.db import transaction

from .models import RecoveryRequest
from .support import transition_request


@admin.register(RecoveryRequest)
class RecoveryRequestAdmin(admin.ModelAdmin):
    list_display = ("reference", "status", "created_at", "updated_at")
    list_filter = ("status",)
    search_fields = ("=reference",)
    readonly_fields = ("reference", "account_name", "contact_email", "details", "status", "created_at", "updated_at")
    fields = readonly_fields
    actions = ("begin_review", "close_requests")

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_process_permission(self, request):
        return bool(request.user.is_active and request.user.is_staff
                    and request.user.has_perm("accounts.change_recoveryrequest"))

    def _transition(self, request, queryset, status):
        count = 0
        with transaction.atomic():
            for row in queryset:
                if transition_request(row, user=request.user, status=status, request=request):
                    self.log_change(request, row, f"受理狀態：{row.status} → {status}；不更動會員資料")
                    count += 1
        self.message_user(request, f"已更新 {count} 筆受理狀態。結案不代表核身通過；本操作不會重設密碼。", messages.SUCCESS)

    @admin.action(description="開始受理所選申請", permissions=["process"])
    def begin_review(self, request, queryset):
        self._transition(request, queryset, RecoveryRequest.Status.REVIEWING)

    @admin.action(description="將所選申請結案（不變更會員資料）", permissions=["process"])
    def close_requests(self, request, queryset):
        self._transition(request, queryset, RecoveryRequest.Status.CLOSED)
