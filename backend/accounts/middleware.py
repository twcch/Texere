"""會員補填生日與逾時點數預扣回收。"""
from urllib.parse import urlencode

from django.conf import settings
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.cache import patch_cache_control

from core.api import api_error
from core.middleware import ECPAY_CALLBACK_PREFIX
from core.texts import site_text

from .reservations import recover_expired


class CreditRecoveryMiddleware:
    """回到寫作或查看餘額時順便清掉本人的逾時預扣，沒有排程也能自動復原。"""

    pages = {
        "books:studio", "books:studio_chapter", "books:my_books", "books:support_packs", "accounts:account",
        "books:book_recaps", "books:book_recap_generate", "api:chat_session", "api:conversation_messages",
        "api:generations", "api:prompt_suggestions", "api:book_prompt_suggestions",
        "api:character_profile_suggestions", "api:prop_profile_suggestions",
    }

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        if request.resolver_match.view_name in self.pages and request.user.is_authenticated:
            recover_expired(request.user)


class BirthDateRequiredMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        # 金流回呼不依會員個人資料決定是否入帳；靜態檔也不可被轉成 HTML。
        if request.path.startswith(ECPAY_CALLBACK_PREFIX):
            return None
        if settings.STATIC_URL and request.path.startswith(settings.STATIC_URL):
            return None
        if request.resolver_match.view_name in {
            "accounts:complete_birth_date", "accounts:login", "accounts:logout",
            "accounts:recovery", "accounts:recovery_setup",
            "accounts:recovery_request",
            "admin:login", "admin:logout",
        }:
            return None
        if not request.user.is_authenticated or request.user.birth_date:
            return None
        destination = reverse("accounts:complete_birth_date")
        if request.path.startswith("/api/"):
            response = api_error(
                "birth_date_required", site_text("account.birth_date_required"), 403,
                redirect_url=destination,
            )
        else:
            next_url = request.get_full_path() if request.method in {"GET", "HEAD"} else reverse("books:my_books")
            response = redirect(destination + "?" + urlencode({"next": next_url}))
        patch_cache_control(response, private=True, no_store=True, max_age=0)
        return response
