"""後台首頁的唯讀摘要；查詢前套用實際註冊的 ModelAdmin 權限。"""
from dataclasses import dataclass, field
from datetime import timedelta

from django.apps import apps
from django.urls import reverse
from django.utils import timezone
from django.utils.http import urlencode

from .operations import operations_report


@dataclass(frozen=True)
class _Card:
    """首頁的一張數字卡：數哪一張表、套用哪些後台清單的篩選條件。"""

    key: str
    model: str                                    # "app_label.ModelName"
    group: str                                    # metrics：一般數字；attention：有值就提醒
    label: str
    description: str
    filters: dict = field(default_factory=dict)   # 同時是後台清單網址的查詢參數
    within: timedelta | None = None               # 只數 created_at 落在最近這段時間的資料

    def filters_at(self, now) -> dict:
        if self.within is None:
            return self.filters
        return {**self.filters, "created_at__gte": now - self.within, "created_at__lte": now}

    def tone(self, value) -> str:
        return "warning" if self.group == "attention" and value else "neutral"


_CARDS = (
    _Card(
        key="books", model="books.Book", group="metrics",
        label="作品總數", description="目前可查閱的作品，包含公開與私人作品。",
    ),
    _Card(
        key="members", model="accounts.User", group="metrics",
        label="會員總數", description="目前可查閱的帳號，包含停用帳號與管理員。",
    ),
    _Card(
        key="payments_review", model="payments.PaymentOrder", group="attention",
        label="付款待人工處理", description="已收到付款，尚待確認未入帳原因。",
        filters={"status__exact": "needs_review"},
    ),
    _Card(
        key="ai_failures", model="audit.AiCallLog", group="attention",
        label="近 24 小時 AI 失敗", description="模型呼叫失敗筆數，不含使用者中途斷線。",
        filters={"status__exact": "failed"}, within=timedelta(hours=24),
    ),
)


def _readable_admin(site, request, model):
    """這個人在後台看得到這張表時，回傳它的 ModelAdmin；看不到就是 None。"""
    model_admin = site._registry.get(model)
    if model_admin is None or not model_admin.has_module_permission(request):
        return None
    if not model_admin.has_view_or_change_permission(request):
        return None
    return model_admin


def admin_operations(site, request):
    """同一指標在清單、摘要和詳細統計都使用相同的後台權限與資料範圍。"""
    if not site.has_permission(request):
        return None

    def source(label):
        model_admin = _readable_admin(site, request, apps.get_model(label))
        return model_admin.get_queryset(request) if model_admin else None

    return operations_report(source)


def _changelist_url(site, model, filters):
    url = reverse(
        f"admin:{model._meta.app_label}_{model._meta.model_name}_changelist",
        current_app=site.name,
    )
    if not filters:
        return url
    return url + "?" + urlencode({
        key: item.isoformat() if hasattr(item, "isoformat") else item
        for key, item in filters.items()
    })


def build_admin_dashboard(site, request, *, now=None) -> dict:
    """每個可見指標至多一筆 count；沒有權限時連 queryset 都不建立。

    沿用 ModelAdmin.get_queryset 保留資料範圍限制，不另走 unrestricted manager。
    不讀取或建立 SiteConfiguration，也不在每張編輯頁共用的 each_context 執行。
    """
    now = now or timezone.now()
    dashboard = {"metrics": [], "attention": [], "generated_at": now}
    if not site.has_permission(request):
        return dashboard

    for card in _CARDS:
        model = apps.get_model(card.model)
        model_admin = _readable_admin(site, request, model)
        if model_admin is None:
            continue
        filters = card.filters_at(now)
        value = model_admin.get_queryset(request).filter(**filters).count()
        dashboard[card.group].append({
            "key": card.key,
            "label": card.label,
            "value": value,
            "url": _changelist_url(site, model, filters),
            "description": card.description,
            "tone": card.tone(value),
        })
    return dashboard
