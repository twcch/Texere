"""登入、註冊與會員中心。

登入與登出直接沿用 Django 的內建 view，只換模板與表單；有內容的只有註冊
（邀請碼與一次性基礎 credits 都在那一個交易裡完成）與會員中心。
"""
from django.contrib import messages
from django.contrib.auth import get_user_model, login, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import LoginView, LogoutView
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.http import HttpResponseRedirect
from django.shortcuts import redirect, render
from django.urls import reverse, reverse_lazy
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods

from audit.services import set_audit_context
from core.models import SiteConfiguration
from core.redirects import same_site_url
from core.texts import site_text

from .emailing import email_enabled, public_base_url, send_security_notice, send_verification_email
from .forms import (
    BirthDateForm,
    InkAuthenticationForm,
    InkPasswordChangeForm,
    ProfileForm,
    RegisterForm,
)
from .models import InviteRedemption, User
from .throttle import is_blocked, record_failure, request_network


class _InviteTaken(Exception):
    """邀請碼在驗證與存檔之間被用完；擲出讓整筆註冊回滾。"""


def _auth_intent(request):
    value = request.POST.get("intent") or request.GET.get("intent")
    return value if value in {"read", "write"} else ""


def _auth_destination(request):
    return reverse({"read": "books:shelf", "write": "books:my_books"}.get(_auth_intent(request), "books:home"))


class InkLoginView(LoginView):
    """登入。已經登入的人直接導走，不必再看一次登入表單。"""

    template_name = "accounts/login.html"
    authentication_form = InkAuthenticationForm
    redirect_authenticated_user = True

    def get_default_redirect_url(self):
        return _auth_destination(self.request)

    def get_context_data(self, **kwargs):
        return {**super().get_context_data(**kwargs), "auth_intent": _auth_intent(self.request)}


class InkLogoutView(LogoutView):
    """登出後回首頁。"""

    next_page = reverse_lazy("books:home")


def _registration_next_url(request):
    """註冊延續登入前的目的地，與 Django 登入採用相同的主機與 HTTPS 限制。"""
    return same_site_url(request, (request.POST.get("next") or request.GET.get("next") or "").strip())


def _register_page(request, form, next_url, *, status=200):
    """註冊頁；form 是 None 代表目前不開放註冊，模板只顯示說明。"""
    return render(
        request,
        "accounts/register.html",
        {"form": form, "next_url": next_url, "auth_intent": _auth_intent(request)},
        status=status,
    )


def _throttled_registration(request, next_url):
    """嘗試太多次：連驗證都不跑——欄位錯誤（帳號／Email 已存在）會變成列舉工具。"""
    messages.error(request, site_text("auth.too_many_attempts"))
    set_audit_context(request, succeeded=False, details={"error_code": "throttled"})
    # 只以未綁定表單回填非機密欄位：不驗證（避免揭露帳號是否存在），不回填密碼與邀請碼。
    refill = {
        name: str(request.POST.get(name, ""))[:254]
        for name in ("username", "email", "pen_name", "birth_date")
    }
    form = RegisterForm(request=request, initial=refill)
    return _register_page(request, form, next_url, status=429)


def _create_member(form, registration_credits):
    """佔用邀請碼、建帳號、發基礎 credits，回傳新會員與實際發放的 credits。

    三件事包在同一個交易裡：邀請碼在驗證通過到真正存檔之間可能被別人用完，
    這時擲 _InviteTaken 讓整筆回滾，不會出現「碼被扣了但帳號沒建成」或
    「帳號建了卻沒發點數」的半套狀態。
    """
    # SQLite IMMEDIATE 會在交易開始就佔住全站寫入權，慢速密碼雜湊先算好。
    user = form.save(commit=False)
    invite = form.invite
    with transaction.atomic():
        # 驗證後到取得寫入權之間可能有另一筆註冊或信箱變更先完成。
        existing = User.objects.filter(
            Q(username__iexact=user.username) | Q(email__iexact=user.email),
        ).values_list("username", flat=True).first()
        if existing is not None:
            if existing.casefold() == user.username.casefold():
                form.add_error("username", site_text("auth.username_taken"))
            else:
                form.add_error("email", site_text("auth.email_taken"))
            return None, 0
        # 邀請碼在交易內以條件式 UPDATE 佔用：驗證與遞增是同一個動作，
        # 兩個人同時拿同一組碼也不會超過設定的次數。
        if invite is not None and not invite.claim():
            raise _InviteTaken
        user.save()
        form.save_m2m()
        if invite is not None:
            InviteRedemption.objects.create(
                invite_code=invite, user=user, code_snapshot=invite.code,
            )
        granted = user.grant_registration_credits(
            registration_credits,
            site_text("auth.welcome_grant", n=f"{registration_credits:,}"),
        )
    return user, registration_credits if granted else 0


@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def register(request):
    """註冊。

    三種註冊模式都在這裡收斂：關閉時連表單都不給（POST 也擋），限邀請時
    表單會多一個必填欄位，開放時就是一般註冊。
    """
    next_url = _registration_next_url(request)
    if request.user.is_authenticated:
        return HttpResponseRedirect(next_url or _auth_destination(request))
    config = SiteConfiguration.get()
    if not config.registration_allowed:
        # 禁止註冊：連表單都不給，POST 也一樣擋在這裡
        set_audit_context(request, details={"registration_mode": config.registration_mode})
        return _register_page(request, None, next_url, status=403)
    if request.method != "POST":
        return _register_page(request, RegisterForm(), next_url)

    network = request_network(request)
    if is_blocked("register", network=network):
        return _throttled_registration(request, next_url)
    form = RegisterForm(request.POST, request=request)
    if not form.is_valid():
        record_failure("register", network=network)
        return _register_page(request, form, next_url)
    try:
        user, credits_granted = _create_member(form, config.registration_credits)
    except _InviteTaken:
        # 驗證通過後才被別人用完；退回表單讓對方換一組
        form.add_error("invite_code", site_text("auth.invite_exhausted"))
        return _register_page(request, form, next_url)

    if user is None:
        record_failure("register", network=network)
        return _register_page(request, form, next_url)
    login(request, user)
    # 驗證信是盡力而為：郵件未啟用或寄不出去都不影響註冊完成。
    send_verification_email(user, base_url=public_base_url(request))
    set_audit_context(
        request,
        target_type="user",
        target_id=user.pk,
        target_repr=f"會員 #{user.pk}",
        details={
            "registration_credits": credits_granted,
            "registration_mode": config.registration_mode,
            "invite_id": form.invite.pk if form.invite else None,
        },
    )
    return HttpResponseRedirect(next_url or _auth_destination(request))


@never_cache
@sensitive_post_parameters()
@login_required
@require_http_methods(["GET", "POST"])
def complete_birth_date(request):
    """舊帳號只補生日，不要求同時修改 Email 或其他既有資料。"""
    next_url = same_site_url(request, request.POST.get("next") or request.GET.get("next"))
    if not next_url or next_url.split("?", 1)[0] == reverse("accounts:complete_birth_date"):
        next_url = reverse("books:my_books")
    if request.user.birth_date:
        return HttpResponseRedirect(next_url)
    form = BirthDateForm(request.POST if request.method == "POST" else None, instance=request.user)
    if request.method == "POST" and form.is_valid():
        # 舊分頁或同時提交只能補一次；不整列寫回 User，以免覆蓋最新餘額。
        changed = User.objects.filter(pk=request.user.pk, birth_date__isnull=True).update(
            birth_date=form.cleaned_data["birth_date"],
        )
        if changed:
            set_audit_context(
                request, target_type="user", target_id=request.user.pk,
                target_repr=f"會員 #{request.user.pk}", details={"changed_fields": ["birth_date"]},
            )
        messages.success(request, site_text("account.birth_date_saved"))
        return HttpResponseRedirect(next_url)
    return render(request, "accounts/complete_birth_date.html", {"form": form, "next_url": next_url})


def _save_profile(request, form):
    """寫入基本資料表單改得到的欄位，並記下這次改了哪些。"""
    changed_fields = [field for field in form.changed_data if field in {"email", "pen_name"}]
    update_fields = list(changed_fields)
    with transaction.atomic():
        if "email" in changed_fields:
            # 另一筆註冊或個人資料更新可能剛用了同一信箱。改信箱時一定一起清空驗證。
            if User.objects.filter(email__iexact=form.instance.email).exclude(pk=request.user.pk).exists():
                form.add_error("email", site_text("account.email_taken"))
                return False
            form.instance.email_verified_at = None
            update_fields.append("email_verified_at")
        # 只改筆名時，不能用舊信箱覆蓋另一筆請求剛驗證的新信箱。
        form.instance.save(update_fields=update_fields)
    set_audit_context(
        request,
        target_type="user",
        target_id=request.user.pk,
        target_repr=f"會員 #{request.user.pk}",
        details={"changed_fields": changed_fields},
    )
    messages.success(request, site_text("account.profile_saved"))
    return True


@sensitive_variables("original_password")
def _change_password(request, form):
    """存下新密碼、保住這一次登入，並寄出密碼已變更的安全通知。"""
    original_password = form.user.password
    user = form.save(commit=False)
    with transaction.atomic():
        # 不讓已通過舊密碼驗證的請求覆蓋剛完成的會員找回、停用或其他改密碼請求。
        if not User.objects.filter(pk=user.pk, is_active=True, password=original_password).exists():
            form.add_error("old_password", site_text("auth.password_incorrect"))
            return False
        user.save(update_fields=["password"])
    # 改密碼會使 session 失效，更新雜湊讓使用者保持登入
    update_session_auth_hash(request, form.user)
    send_security_notice(form.user, "password_changed")
    set_audit_context(
        request,
        target_type="user",
        target_id=request.user.pk,
        target_repr=f"會員 #{request.user.pk}",
    )
    messages.success(request, site_text("account.password_saved"))
    return True


def _account_overview(user, payment_page_number):
    """會員中心的總覽：作品與購買的統計數字，加上分頁的付款訂單。"""
    book_stats = user.books.with_chapter_stats().aggregate(
        book_count=Count("pk"), total_words=Sum("_total_words", default=0),
    )
    purchases = user.support_pack_purchases.all()
    payment_page = Paginator(user.payment_orders.all(), 10).get_page(payment_page_number)
    return {
        "book_count": book_stats["book_count"],
        "total_words": book_stats["total_words"],
        "purchase_count": purchases.count(),
        "last_purchase": purchases.first(),
        "payment_orders": payment_page.object_list,
        "payment_page_obj": payment_page,
        "payment_page_range": payment_page.paginator.get_elided_page_range(
            payment_page.number, on_each_side=1, on_ends=1,
        ),
    }


@sensitive_post_parameters()
@login_required
@require_http_methods(["GET", "POST"])
def account(request):
    """會員中心：基本資料、修改密碼與分頁付款訂單。兩張表單以 form_type 區分。"""
    profile_form = ProfileForm(instance=request.user)
    password_form = InkPasswordChangeForm(user=request.user)

    if request.method == "POST":
        form_type = request.POST.get("form_type")
        if form_type == "profile":
            # 綁定重新查出的實例：驗證失敗時頁首與側欄仍顯示已儲存的筆名。
            stored_user = get_user_model().objects.get(pk=request.user.pk)
            profile_form = ProfileForm(request.POST, instance=stored_user)
            if profile_form.is_valid() and _save_profile(request, profile_form):
                return redirect("accounts:account")
        elif form_type == "password":
            password_form = InkPasswordChangeForm(user=request.user, data=request.POST)
            if password_form.is_valid() and _change_password(request, password_form):
                return redirect("accounts:account")

    return render(
        request,
        "accounts/account.html",
        {
            "profile_form": profile_form,
            "password_form": password_form,
            "email_enabled": email_enabled(),
            **_account_overview(request.user, request.GET.get("payment_page")),
        },
    )
