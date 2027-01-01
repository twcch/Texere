"""會員自助的帳號停用與個資匯出頁。"""
import json

from django.contrib import messages
from django.contrib.auth import logout
from django.contrib.auth.decorators import login_required
from django.core.serializers.json import DjangoJSONEncoder
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_http_methods

from audit.services import set_audit_context
from core.texts import site_text

from .emailing import send_security_notice
from .forms import DeactivateAccountForm
from .lifecycle import account_export, claim_export_slot, deactivate_account


@login_required
@never_cache
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def deactivate(request):
    form = DeactivateAccountForm(request.POST if request.method == "POST" else None, user=request.user)
    if request.method == "POST" and form.is_valid():
        user = request.user
        changed = deactivate_account(request, user)
        if changed:
            send_security_notice(user, "account_deactivated")
        logout(request)
        if changed:
            messages.success(request, site_text("account.deactivated"))
        else:
            messages.error(request, site_text("account.deactivate_wrong_password"))
        return redirect("accounts:login")
    return render(request, "accounts/deactivate.html", {"form": form}, status=200)


@login_required
@never_cache
@require_GET
def export_data(request):
    if not claim_export_slot(request.user):
        set_audit_context(request, succeeded=False, details={"error_code": "throttled"})
        return render(request, "accounts/export_throttled.html", status=429)
    payload = account_export(request.user)
    set_audit_context(
        request, action="account.exported", target_type="user", target_id=request.user.pk,
        target_repr=f"會員 #{request.user.pk}", details={"books": len(payload["books"])},
    )
    body = json.dumps(payload, ensure_ascii=False, indent=2, cls=DjangoJSONEncoder)
    response = HttpResponse(body, content_type="application/json; charset=utf-8")
    stamp = timezone.localdate().isoformat()
    response["Content-Disposition"] = f'attachment; filename="texere-account-{request.user.pk}-{stamp}.json"'
    response["Cache-Control"] = "no-store"
    return response
