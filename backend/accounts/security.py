"""後台通行驗證與登入裝置辨識。裝置 Cookie 只用於提醒，不賦予任何權限。"""
from datetime import timedelta
from time import time
from urllib.parse import urlencode
from uuid import UUID

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import SESSION_KEY
from django.contrib.auth.signals import user_logged_in
from django.core.cache import cache
from django.db import transaction
from django.dispatch import receiver
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import salted_hmac

from core.texts import site_text

from .models import AdminAuthenticator, LoginDevice, SecurityNotice, User
from .throttle import request_network

GRANT = "texere_admin_grant"
READ_SECONDS = 4 * 3600
WRITE_SECONDS = 10 * 60
COOKIE = "texere_device"
COOKIE_LIFETIME = 90 * 86400
NOTICE_LIMIT = 10


def _recent_grant(request):
    grant = request.session.get(GRANT)
    if not isinstance(grant, dict) or grant.get("user") != request.user.pk:
        return False
    max_age = READ_SECONDS if request.method in ("GET", "HEAD", "OPTIONS") else WRITE_SECONDS
    issued = grant.get("issued")
    if type(issued) is not int or not 0 <= time() - issued < max_age:
        return False
    # 重新綁定後，即使舊瀏覽器的登入時間仍有效也必須再次驗證。
    try:
        revision = UUID(str(grant.get("revision")))
    except ValueError:
        return False
    return AdminAuthenticator.objects.filter(user=request.user, revision=revision).exists()


class AccountSecurityMiddleware:
    """前台與後台共用登入 Session，在路由解析後把關整個 admin 命名空間。"""

    def __init__(self, get_response):
        self.get_response = get_response

    def process_view(self, request, view_func, view_args, view_kwargs):
        match = request.resolver_match
        if not settings.ADMIN_MFA_REQUIRED or "admin" not in match.app_names or match.view_name == "admin:logout":
            return None
        user = request.user
        if not user.is_active or not user.is_staff or _recent_grant(request):
            return None
        # 不保存或自動重播敏感 POST。未送出的表單可在驗證後重新操作。
        if request.method != "GET":
            messages.warning(request, site_text("security.retry"))
        destination = reverse("accounts:admin_verify")
        return redirect(destination + "?" + urlencode({"next": request.path}))

    def __call__(self, request):
        old_key = request.session.session_key
        response = self.get_response(request)
        new_key = request.session.session_key
        if new_key and response.status_code < 500:
            if getattr(request, "_new_login", False):
                _recognize_browser(request, response)
            elif new_key != old_key and request.session.get(SESSION_KEY):
                # 修改密碼或後台再驗證都會輪換 Session。
                _remember_session(request, request.user)
        return response


def _display_device(request):
    agent = request.META.get("HTTP_USER_AGENT", "")[:512].lower()
    systems = (
        ("iphone", "iPhone"), ("ipad", "iPad"), ("android", "Android"),
        ("windows", "Windows"), ("macintosh", "Mac"), ("linux", "Linux"),
    )
    browsers = (
        ("edg/", "Edge"), ("edgios/", "Edge"), ("edga/", "Edge"),
        ("firefox/", "Firefox"), ("fxios/", "Firefox"), ("opr/", "Opera"),
        ("crios/", "Chrome"), ("chrome/", "Chrome"), ("safari/", "Safari"),
    )
    system = next((name for test, name in systems if test in agent), "其他裝置")
    browser = next((name for test, name in browsers if test in agent), "其他瀏覽器")
    return f"{system} · {browser}"


def _remember_session(request, user):
    LoginDevice.objects.update_or_create(
        session_id=request.session.session_key,
        defaults={"user": user, "device": _display_device(request), "network": request_network(request)},
    )


@receiver(user_logged_in, dispatch_uid="texere.remember_login")
def _login(sender, request, user, **kwargs):
    if request is not None and request.session.session_key:
        request.session.pop(GRANT, None)
        _remember_session(request, user)
        request._new_login = True


def _fingerprint(value):
    return salted_hmac("accounts.device-notice", value, algorithm="sha256").hexdigest()


def _recognize_browser(request, response):
    user = request.user
    browser = _fingerprint(f"{user.pk}|{_display_device(request)}")
    network = _fingerprint(request_network(request))
    expected = f"{browser}.{network}"
    previous = request.get_signed_cookie(COOKIE, default="", max_age=COOKIE_LIFETIME)
    if previous != expected and request.resolver_match.view_name != "accounts:register":
        kind = SecurityNotice.Kind
        _notice(user, kind.DIFFERENT_NETWORK if previous.startswith(browser + ".") else kind.FIRST_SEEN)
    response.set_signed_cookie(
        COOKIE, expected, max_age=COOKIE_LIFETIME, secure=settings.SESSION_COOKIE_SECURE,
        httponly=True, samesite="Lax",
    )


def _notice(user, kind):
    # 同類事件半小時只寄一次；站內仍會顯示不同時間的最近幾次異常。
    now = timezone.now()
    with transaction.atomic():
        notices = SecurityNotice.objects.filter(user=user)
        if notices.filter(kind=kind, created_at__gt=now - timedelta(minutes=30)).exists():
            return
        notice = SecurityNotice.objects.create(user=user, kind=kind, created_at=now)
        keep = notices.order_by("-pk").values("pk")[:NOTICE_LIMIT]
        notices.exclude(pk__in=keep).delete()
    if settings.EMAIL_ENABLED and user.email_verified_at and user.email:
        from core.outbox import deliver_mail

        subject = f"綴章安全提醒｜{notice.get_kind_display()}"
        body = (
            f"{timezone.localtime(now):%Y/%m/%d %H:%M}（台灣時間）偵測到{notice.get_kind_display()}。"
            "若非本人操作，請直接前往綴章會員中心查看登入裝置，登出陌生裝置並變更密碼。"
            "請勿將密碼或驗證碼提供給他人。"
        )
        deliver_mail(subject, body, user.email)


def warn_failed_login(identifier):
    """達到提醒門檻才查會員，含前後台跨網段失敗，回應仍沿用原本的登入錯誤。"""
    if not identifier:
        return
    key = "security:failed:" + _fingerprint(identifier.strip().casefold())
    if cache.add(key, 1, timeout=900):
        return
    try:
        count = cache.incr(key)
    except ValueError:
        return
    if count == 5:
        user = User.objects.filter(username__iexact=identifier, is_active=True).first()
        if user:
            _notice(user, SecurityNotice.Kind.FAILED_LOGINS)
