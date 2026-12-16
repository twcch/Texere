"""後台首頁的唯讀摘要；查詢前套用實際註冊的 ModelAdmin 權限。"""
from datetime import timedelta

from django.apps import apps
from django.urls import reverse
from django.utils import timezone
from django.utils.http import urlencode


def build_admin_dashboard(site, request, *, now=None) -> dict:
    """每個可見指標至多一筆 count；沒有權限時連 queryset 都不建立。

    沿用 ModelAdmin.get_queryset 保留資料範圍限制，不另走 unrestricted manager。
    不讀取或建立 SiteConfiguration，也不在每張編輯頁共用的 each_context 執行。
    """
    now = now or timezone.now()
    since = now - timedelta(hours=24)
    dashboard = {"metrics": [], "attention": [], "generated_at": now}
    if not site.has_permission(request):
        return dashboard

    specs = (
        {
            "key": "books", "model": "books.Book", "group": "metrics",
            "label": "作品總數", "description": "目前可查閱的作品，包含公開與私人作品。",
            "filters": {},
        },
        {
            "key": "members", "model": "accounts.User", "group": "metrics",
            "label": "會員總數", "description": "目前可查閱的帳號，包含停用帳號與管理員。",
            "filters": {},
        },
        {
            "key": "payments_review", "model": "payments.PaymentOrder", "group": "attention",
            "label": "付款待人工處理", "description": "已收到付款，尚待確認未入帳原因。",
            "filters": {"status__exact": "needs_review"},
        },
        {
            "key": "ai_failures", "model": "audit.AiCallLog", "group": "attention",
            "label": "近 24 小時 AI 失敗", "description": "模型呼叫失敗筆數，不含使用者中途斷線。",
            "filters": {
                "status__exact": "failed",
                "created_at__gte": since,
                "created_at__lte": now,
            },
        },
    )
    for spec in specs:
        model = apps.get_model(spec["model"])
        model_admin = site._registry.get(model)
        if model_admin is None or not model_admin.has_module_permission(request):
            continue
        if not model_admin.has_view_or_change_permission(request):
            continue

        value = model_admin.get_queryset(request).filter(**spec["filters"]).count()
        url = reverse(
            f"admin:{model._meta.app_label}_{model._meta.model_name}_changelist",
            current_app=site.name,
        )
        if spec["filters"]:
            url += "?" + urlencode({
                key: item.isoformat() if hasattr(item, "isoformat") else item
                for key, item in spec["filters"].items()
            })
        dashboard[spec["group"]].append({
            "key": spec["key"],
            "label": spec["label"],
            "value": value,
            "url": url,
            "description": spec["description"],
            "tone": "warning" if spec["group"] == "attention" and value else "neutral",
        })
    return dashboard
