"""會員工作階段管理，以及完成後台登入／近期再驗證的唯一網頁。"""
from django.contrib import messages
from django.contrib.auth import HASH_SESSION_KEY, SESSION_KEY
from django.contrib.auth.decorators import login_required
from django.contrib.sessions.models import Session
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from audit.services import set_audit_context
from core.redirects import same_site_url
from core.texts import site_text

from .admin_mfa import verify_admin
from .models import AdminAuthenticator, LoginDevice, SecurityNotice
from .security import NOTICE_LIMIT


@never_cache
@sensitive_post_parameters()
@login_required
@require_http_methods(["GET", "POST"])
def admin_verify(request):
    if not request.user.is_active or not request.user.is_staff:
        raise Http404
    target = same_site_url(request, request.POST.get("next") or request.GET.get("next", "")) or ""
    if not target.startswith(reverse("admin:index")):
        target = reverse("admin:index")
    enrolled = AdminAuthenticator.objects.filter(user=request.user).exists()
    error = ""
    if request.method == "POST" and enrolled:
        error = verify_admin(request)
        set_audit_context(request, target_type="user", target_id=request.user.pk, details={"verified": not error})
        if not error:
            return redirect(target)
    return render(request, "accounts/admin_verify.html", {
        "next": target, "enrolled": enrolled, "error_key": error,
    })


def _devices(request):
    # 修改密碼後，其他裝置的 session 雖然未過期，但 Django 已不再允許使用。
    user = request.user
    auth_hash = user.get_session_auth_hash()
    active = LoginDevice.objects.filter(
        user=user, session__expire_date__gt=timezone.now(),
    ).select_related("session").order_by("-signed_in_at", "id")
    for item in active:
        data = item.session.get_decoded()
        if data.get(SESSION_KEY) == str(user.pk) and data.get(HASH_SESSION_KEY) == auth_hash:
            # 模板只收到可顯示的資料和獨立的裝置 UUID，不傳入 session 或 cookie。
            yield {
                "id": item.pk, "current": item.session_id == request.session.session_key,
                "device": item.device, "network": item.network, "signed_in_at": item.signed_in_at,
            }


@never_cache
@login_required
@require_GET
def devices(request):
    return render(request, "accounts/devices.html", {
        "devices": list(_devices(request)),
        "notices": SecurityNotice.objects.filter(user=request.user).order_by("-pk")[:NOTICE_LIMIT],
    })


@never_cache
@login_required
@require_POST
def revoke_device(request, device_id=None):
    others = LoginDevice.objects.filter(user=request.user).exclude(session_id=request.session.session_key)
    if device_id:
        others = others.filter(pk=device_id)
    with transaction.atomic():
        sessions = Session.objects.filter(pk__in=others.values("session_id"))
        _, removed = sessions.delete()
        count = removed.get("sessions.Session", 0)
        if device_id and not count:
            raise Http404
    set_audit_context(request, target_type="user", target_id=request.user.pk, details={"revoked": count})
    messages.success(request, site_text("security.signed_out"))
    return redirect("accounts:devices")
