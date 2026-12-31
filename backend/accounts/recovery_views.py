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

from .emailing import send_security_notice
from .models import UserRecoveryCode
from .recovery import password_fingerprint, recover_password, replace_codes
from .recovery_forms import RecoveryForm, RecoverySetupForm
from .throttle import is_blocked, record_failure, request_network


def _attempt_blocked(scope, identifier, request):
    """這次嘗試超過節流上限就回 True；還沒超過就把它記上去。"""
    network = request_network(request)
    if is_blocked(scope, identifier=identifier, network=network):
        return True
    record_failure(scope, identifier=identifier, network=network)
    return False


@sensitive_variables("codes")
def _issue_codes(request, form):
    """確認目前密碼後換發整組備援碼；換不成就把原因掛到表單上，回 None。"""
    if _attempt_blocked("recovery_setup", str(request.user.pk), request):
        form.add_error(None, site_text("auth.too_many_attempts"))
        return None
    try:
        codes = replace_codes(request.user, form.cleaned_data["password"])
    except DatabaseError:
        form.add_error(None, site_text("recovery.invalid"))
        return None
    if codes is None:
        form.add_error("password", site_text("auth.password_incorrect"))
    return codes


@never_cache
@sensitive_post_parameters("password")
@login_required
@require_http_methods(["GET", "POST"])
@sensitive_variables("codes")
def recovery_setup(request):
    form = RecoverySetupForm(request.POST if request.method == "POST" else None)
    codes = None
    if request.method == "POST" and form.is_valid():
        codes = _issue_codes(request, form)
        if codes:
            log_event(
                category="account", action="account.recovery_codes_replaced",
                description="更新帳號備援碼", actor=request.user,
            )
            form = RecoverySetupForm()
    remaining = UserRecoveryCode.objects.filter(
        user=request.user,
        used_at__isnull=True,
        password_fingerprint=password_fingerprint(request.user.password),
    ).count()
    return render(
        request,
        "accounts/recovery_setup.html",
        {"form": form, "codes": codes, "remaining": remaining},
    )


def _reset_with_code(form, *, blocked):
    """用表單裡的備援碼重設密碼，成功回 True。

    被節流時不嘗試，回報的失敗和碼不對時一樣，不讓人從回應看出節流狀態。
    """
    if blocked:
        return False
    try:
        return recover_password(
            form.cleaned_data["username"],
            form.cleaned_data["recovery_code"],
            form.cleaned_data["new_password1"],
        )
    except ValidationError as error:
        form.add_error("new_password1", error)
    except DatabaseError:
        pass  # 交易已回滾，保留備援碼並以同一訊息提供重試。
    return False


def _notify_owner(username):
    owner = get_user_model().objects.filter(username=username).first()
    if owner is not None:
        send_security_notice(owner, "password_recovered")


@never_cache
@sensitive_post_parameters("recovery_code", "new_password1", "new_password2")
@require_http_methods(["GET", "POST"])
def recovery(request):
    if request.method == "GET":
        return render(request, "accounts/recovery.html", {"form": RecoveryForm()})

    form = RecoveryForm(request.POST)
    # 表單還沒驗就先計數：亂填的嘗試也算一次，帳號取送來的原文。
    blocked = _attempt_blocked("recovery", str(request.POST.get("username", ""))[:150], request)
    if form.is_valid():
        if _reset_with_code(form, blocked=blocked):
            log_event(
                category="auth", action="auth.password_recovered", description="以備援碼重設密碼",
            )
            _notify_owner(form.cleaned_data["username"])
            messages.success(request, site_text("recovery.success"))
            return redirect("accounts:login")
        form.add_error(None, site_text("recovery.invalid"))
    return render(request, "accounts/recovery.html", {"form": form})
