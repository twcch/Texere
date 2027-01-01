"""模板的共用上下文：全站設定與對話視窗的文案。

兩個 processor 都掛在 settings.TEMPLATES 裡，每一次 render 都會跑到，
所以都以「能不做就不做」為原則：site() 讀的是快取好的設定，
chat() 在沒登入或功能關掉時直接回空 dict。
"""
from .models import SiteConfiguration
from .texts import format_site_text, request_site_texts


def security(request):
    """CSP nonce：模板裡的行內 `<script>` 要帶 `nonce="{{ csp_nonce }}"` 才會被瀏覽器執行。"""
    return {"csp_nonce": getattr(request, "csp_nonce", "")}


def _is_admin_page(request) -> bool:
    """後台有自己的上下文，不需要前台站名設定或聊天元件。"""
    match = getattr(request, "resolver_match", None)
    return match is not None and "admin" in match.app_names


def site(request):
    """每一頁都拿得到的 `site_config`。

    只暴露非機密欄位到前台模板：API 金鑰這類機密永遠不進 template context，
    否則一個不小心 `{{ site_config }}` 就把金鑰印在頁面上了。
    """
    if _is_admin_page(request):
        return {}
    config = SiteConfiguration.get()
    from accounts.auth_navigation import auth_navigation

    request._texere_chat_enabled = config.chat_enabled
    return {
        **auth_navigation(request, config),
        "site_config": {
            "site_name": config.site_name,
            "site_name_latin": config.site_name_latin,
            "terms_url": config.terms_url,
            "privacy_url": config.privacy_url,
            "support_url": config.support_url,
            "registration_credits": config.registration_credits,
            "registration_allowed": config.registration_allowed,
            "registration_needs_invite": config.registration_needs_invite,
            "chat_enabled": config.chat_enabled,
        }
    }


# 對話視窗的 JS 要用到的文案。鍵名是 JS 端的識別字，值取自「網站文案」，
# 營運端改了字，視窗裡的字跟著變。
CHAT_TEXT_KEYS = {
    "title": "chat.title",
    "noHistory": "chat.no_history",
    "deleteChat": "chat.delete",
    "deleteConfirm": "chat.delete_confirm",
    "thinking": "chat.thinking",
    "loading": "ui.chat_loading",
    "preparing": "ui.chat_send_pending",
    "cost": "chat.cost",
    "rate": "chat.rate",
    "estimate": "chat.estimate",
    "errNetwork": "chat.error_network",
    "send": "chat.send",
    "stop": "chat.stop",
    "bookNone": "chat.book_none",
    "bookEmpty": "chat.book_empty",
    "bookAttached": "chat.book_attached",
    "bookDetached": "chat.book_detached",
}


def chat(request):
    """對話視窗的引導資料。

    只有真的會渲染視窗時才組——沒登入或後台關掉這個功能的頁面，
    不必為了一個不存在的元件多做事。模型清單與對話歷史不在這裡：
    那些等使用者真的打開視窗再向 API 拿，免得每一頁載入都多打幾次資料庫。
    """
    if _is_admin_page(request):
        return {}
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {}
    enabled = getattr(request, "_texere_chat_enabled", None)
    if enabled is None:
        enabled = SiteConfiguration.get().chat_enabled
    if not enabled:
        return {}
    texts = request_site_texts(request)
    return {
        "chat_texts": {key: format_site_text(texts, text_key) for key, text_key in CHAT_TEXT_KEYS.items()},
    }
