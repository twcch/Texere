"""Texere 後台入口：外觀沿用 Django 原生後台，這裡只管站名、導覽順序與首頁摘要。"""
from django.contrib.admin import AdminSite

from accounts.forms import ThrottledAdminAuthenticationForm

from .admin_dashboard import admin_operations, build_admin_dashboard

# 未列出的新 app/model 仍保留 Django 權限與預設名稱，接在已知項目之後。
APP_ORDER = ("advertising", "payments", "accounts", "books", "chat", "core", "audit", "auth", "admin")
MODEL_ORDER = {
    "advertising": ("AdSenseConfiguration", "AdPlacement"),
    "accounts":("User", "CreditTransaction", "CreditReservation", "SupportPack", "SupportPackPurchase", "InviteCode", "InviteRedemption"),
    "books": ("Book", "Chapter", "Character", "Prop", "LlmModel", "Genre", "GenreStyleSample", "PromptPresetField"),
    "core": ("SiteConfiguration", "SystemPrompt", "SiteText"),
    "audit": ("ActivityLog", "AiCallLog"),
}


class TexereAdminSite(AdminSite):
    site_header = "Texere 綴章營運後台"
    site_title = "Texere 後台"
    index_title = "營運總覽"
    # 後台登入頁與前台共用同一套暴力嘗試節流
    login_form = ThrottledAdminAuthenticationForm

    def get_app_list(self, request, app_label=None):
        """保留 Django 的模型權限與 URL 組裝，僅調整導覽順序。"""
        app_list = super().get_app_list(request, app_label)
        app_rank = {label: position for position, label in enumerate(APP_ORDER)}
        app_list.sort(key=lambda app: (app_rank.get(app["app_label"], len(app_rank)), app["name"]))
        for app in app_list:
            model_rank = {name: position for position, name in enumerate(MODEL_ORDER.get(app["app_label"], ()))}
            app["models"].sort(key=lambda model: (
                model_rank.get(model["object_name"], len(model_rank)), model["name"],
            ))
        return app_list

    def index(self, request, extra_context=None):
        """只有首頁讀取摘要；清單與編輯頁不負擔額外統計查詢。"""
        context = {
            **(extra_context or {}),
            "admin_dashboard": build_admin_dashboard(self, request),
            "operations": admin_operations(self, request),
        }
        return super().index(request, extra_context=context)
