"""可獨立於寄信服務使用的自助找回入口。"""
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import DatabaseError
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods

from audit.services import log_event
from core.texts import site_text

from .models import UserRecoveryCode
from .recovery import password_fingerprint, recover_password, replace_codes
from .recovery_forms import RecoveryForm, RecoverySetupForm
from .throttle import is_blocked, record_failure, request_network


@never_cache
@sensitive_post_parameters("password")
@login_required
@require_http_methods(["GET", "POST"])
@sensitive_variables("codes")
def recovery_setup(request):
    form = RecoverySetupForm(request.POST if request.method == "POST" else None)
    codes = None
    if request.method == "POST" and form.is_valid():
        identifier = str(request.user.pk)
        network = request_network(request)
        if is_blocked("recovery_setup", identifier=identifier, network=network):
            form.add_error(None, site_text("auth.too_many_attempts"))
        else:
            record_failure("recovery_setup", identifier=identifier, network=network)
            try:
                codes = replace_codes(request.user, form.cleaned_data["password"])
            except DatabaseError:
                form.add_error(None, site_text("recovery.invalid"))
                codes = None
            if codes is None and not form.errors:
                form.add_error("password", site_text("auth.password_incorrect"))
            elif codes:
                log_event(category="account", action="account.recovery_codes_replaced", description="更新帳號備援碼", actor=request.user)
                form = RecoverySetupForm()
    count = UserRecoveryCode.objects.filter(
        user=request.user, used_at__isnull=True, password_fingerprint=password_fingerprint(request.user.password),
    ).count()
    return render(request, "accounts/recovery_setup.html", {"form": form, "codes": codes, "remaining": count})


@never_cache
@sensitive_post_parameters("recovery_code", "new_password1", "new_password2")
@require_http_methods(["GET", "POST"])
def recovery(request):
    form = RecoveryForm(request.POST if request.method == "POST" else None)
    if request.method == "POST":
        identifier = str(request.POST.get("username", ""))[:150]
        network = request_network(request)
        blocked = is_blocked("recovery", identifier=identifier, network=network)
        if not blocked:
            record_failure("recovery", identifier=identifier, network=network)
        if form.is_valid():
            recovered = False
            if not blocked:
                try:
                    recovered = recover_password(
                        form.cleaned_data["username"], form.cleaned_data["recovery_code"], form.cleaned_data["new_password1"],
                    )
                except ValidationError as error:
                    form.add_error("new_password1", error)
                except DatabaseError:
                    pass  # 交易已回滾，保留備援碼並以同一訊息提供重試。
            if recovered:
                log_event(category="auth", action="auth.password_recovered", description="以備援碼重設密碼")
                from .emailing import send_security_notice

                owner = get_user_model().objects.filter(username=form.cleaned_data["username"]).first()
                if owner is not None:
                    send_security_notice(owner, "password_recovered")
                messages.success(request, site_text("recovery.success"))
                return redirect("accounts:login")
            form.add_error(None, site_text("recovery.invalid"))
    return render(request, "accounts/recovery.html", {"form": form})
