"""信箱驗證：重寄（登入後、節流）與點擊連結（不需登入）。"""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from audit.services import set_audit_context
from core.texts import site_text

from .emailing import (
    claim_resend_slot,
    email_enabled,
    mark_email_verified,
    public_base_url,
    send_verification_email,
    verify_email_token,
)


@login_required
@require_POST
def send_verification(request):
    if not email_enabled():
        messages.error(request, site_text("email.unavailable"))
        return redirect("accounts:account")
    if not claim_resend_slot(request.user):
        messages.error(request, site_text("email.resend_throttled"))
        set_audit_context(request, succeeded=False, details={"error_code": "throttled"})
        return redirect("accounts:account")
    if send_verification_email(request.user, base_url=public_base_url(request)):
        messages.success(request, site_text("email.sent"))
    else:
        messages.error(request, site_text("email.unavailable"))
    return redirect("accounts:account")


@never_cache
@require_GET
def verify_email(request, token):
    user = verify_email_token(token)
    if user is None or not mark_email_verified(user):
        messages.error(request, site_text("email.verify_invalid"))
        set_audit_context(request, succeeded=False, details={"error_code": "invalid_token"})
    else:
        messages.success(request, site_text("email.verified"))
        set_audit_context(request, action="account.email_verified", target_type="user", target_id=user.pk,
                          target_repr=f"會員 #{user.pk}")
    return redirect("accounts:account" if request.user.is_authenticated else "accounts:login")
