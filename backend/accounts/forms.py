"""登入、註冊與會員中心的表單。

共同的兩件事：欄位一律掛上站內的 `input` 樣式類別，錯誤訊息一律走
後台可編輯的網站文案——營運端要改口吻時不必動程式碼。

Email 在這裡統一轉小寫後才比對唯一性；資料庫沒有大小寫不敏感的唯一索引，
不先正規化的話 `A@x.com` 與 `a@x.com` 會變成兩個帳號。
"""
from django import forms
from django.contrib.admin.forms import AdminAuthenticationForm
from django.contrib.auth.forms import (
    AdminPasswordChangeForm,
    AuthenticationForm,
    PasswordChangeForm,
    UserCreationForm,
)
from django.contrib.auth.hashers import check_password
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from core.models import SiteConfiguration
from core.texts import site_text

from .form_copy import EditableFormCopyMixin, password_help_text
from .models import InviteCode, User
from .throttle import clear_failures, is_blocked, record_failure, request_network


def _birth_date_input():
    """生日用瀏覽器原生的日期欄位；原生欄位只收 ISO 格式的值。"""
    return forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"})


def _limit_to_today(birth_date):
    """生日不會在未來：日期選擇器最多選到今天，並讓瀏覽器自動帶入生日。"""
    birth_date.widget.attrs.update({
        "autocomplete": "bday", "max": timezone.localdate().isoformat(),
    })


class ThrottledLoginMixin:
    """登入表單共用的暴力嘗試節流：同一帳號或同一來源連續失敗達上限就拒絕，成功後歸零。

    放在 clean() 外層：被擋下時連 authenticate 都不呼叫，攻擊者拿不到「密碼對不對」的訊號；
    訊息與登入失敗一樣不分帳號存不存在。
    """

    throttle_scope = "login"

    def clean(self):
        """先看有沒有被擋，再交給 Django 驗證；失敗累計、成功歸零。"""
        identifier = self.cleaned_data.get("username") or ""
        network = request_network(getattr(self, "request", None))
        if is_blocked(self.throttle_scope, identifier=identifier, network=network):
            raise forms.ValidationError(site_text("auth.too_many_attempts"), code="throttled")
        try:
            cleaned = super().clean()
        except forms.ValidationError:
            from .security import warn_failed_login

            record_failure(self.throttle_scope, identifier=identifier, network=network)
            warn_failed_login(identifier)
            raise
        # 必填欄位未通過時，Django 不會執行認證，也不會拋出登入錯誤。
        if self.get_user() is not None:
            clear_failures(self.throttle_scope, identifier=identifier, network=network)
        return cleaned


class InkAuthenticationForm(EditableFormCopyMixin, ThrottledLoginMixin, AuthenticationForm):
    """登入表單。只換樣式與錯誤訊息，驗證邏輯完全沿用 Django。

    錯誤訊息刻意不分「帳號不存在」與「密碼錯誤」——分開講等於送給攻擊者
    一個帳號存在與否的探測器。
    """

    def __init__(self, *args, **kwargs):
        """套上站內樣式，並把錯誤訊息換成後台可編輯的文案。"""
        super().__init__(*args, **kwargs)
        self.fields["username"].widget.attrs.update({"class": "input", "autofocus": True})
        self.fields["password"].widget.attrs.update({"class": "input"})
        self.fields["username"].label = site_text("auth.username")
        self.fields["password"].label = site_text("auth.password")


class ThrottledAdminAuthenticationForm(ThrottledLoginMixin, AdminAuthenticationForm):
    """後台登入頁：同一套節流，訊息直接用網站文案。"""


class RegisterForm(EditableFormCopyMixin, UserCreationForm):
    """註冊表單。全站設定切到「僅限邀請註冊」時才會出現邀請碼欄位。

    邀請碼猜錯會依來源網段節流：碼本身猜不到，但也不給人無限次試。
    """

    email = forms.EmailField(required=True)
    pen_name = forms.CharField(max_length=50, required=False)
    invite_code = forms.CharField(
        max_length=20, required=False, widget=forms.PasswordInput(attrs={"autocomplete": "off"}),
    )

    class Meta(UserCreationForm.Meta):
        model = User
        fields = ("username", "email", "pen_name", "birth_date")
        widgets = {"birth_date": _birth_date_input()}

    def __init__(self, *args, request=None, **kwargs):
        """依全站設定決定要不要出現邀請碼欄位。

        不需要邀請碼時直接把欄位刪掉，而不是設成選填：欄位不存在，
        就不可能被偽造的表單塞值進來。request 只用來取得節流用的來源網段。
        """
        super().__init__(*args, **kwargs)
        self.network = request_network(request)
        self.config = SiteConfiguration.get()
        self.invite = None   # 驗過的邀請碼，view 存檔後據此記錄使用
        if self.config.registration_needs_invite:
            self.fields["invite_code"].required = True
            self.fields["invite_code"].label = site_text("auth.invite_label")
            self.fields["invite_code"].help_text = site_text("auth.invite_hint")
            self.fields["invite_code"].widget.attrs["placeholder"] = site_text("auth.invite_placeholder")
        else:
            del self.fields["invite_code"]
        for field in self.fields.values():
            field.widget.attrs.update({"class": "input"})
        for name, key in {
            "username": "auth.username", "email": "auth.email", "pen_name": "auth.pen_name",
            "birth_date": "auth.birth_date",
            "password1": "auth.password", "password2": "auth.password_confirm",
        }.items():
            self.fields[name].label = site_text(key)
        self.fields["username"].help_text = site_text(
            "auth.username_help", max_length=self.fields["username"].max_length,
        )
        self.fields["pen_name"].help_text = site_text("auth.pen_name_help")
        self.fields["birth_date"].help_text = site_text("auth.birth_date_help")
        _limit_to_today(self.fields["birth_date"])
        self.fields["password1"].help_text = password_help_text()
        self.fields["password2"].help_text = site_text("auth.password_confirm_help")

    def clean_email(self):
        """Email 統一轉小寫後比對唯一性，避免大小寫不同就多開一個帳號。"""
        email = self.cleaned_data["email"].strip().lower()
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError(site_text("auth.email_taken"))
        return email

    def clean_invite_code(self):
        """先在表單層給出可讀的錯誤；真正的佔用在存檔時才做，避免驗證完被別人用光。"""
        raw = self.cleaned_data.get("invite_code", "").strip().upper()
        if not raw:
            return raw
        if is_blocked("invite", network=self.network):
            raise forms.ValidationError(site_text("auth.too_many_attempts"), code="throttled")
        invite = InviteCode.objects.filter(code=raw).first()
        if invite is None:
            record_failure("invite", network=self.network)
            raise forms.ValidationError(site_text("auth.invite_invalid"))
        reason = invite.unusable_reason()
        if reason:
            record_failure("invite", network=self.network)
            raise forms.ValidationError(site_text(f"auth.invite_{reason}"))
        self.invite = invite
        return raw


class BirthDateForm(EditableFormCopyMixin, forms.ModelForm):
    """舊會員首次補填生日；已填生日不接受前台覆寫。"""

    class Meta:
        model = User
        fields = ("birth_date",)
        widgets = {"birth_date": _birth_date_input()}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        field = self.fields["birth_date"]
        field.label = site_text("account.birth_date")
        field.help_text = site_text("account.birth_date_help")
        field.disabled = bool(self.instance.birth_date)
        field.widget.attrs["class"] = "input"
        _limit_to_today(field)


class ProfileForm(EditableFormCopyMixin, forms.ModelForm):
    """會員中心：基本資料。帳號與已填生日只能由管理員更正。"""

    class Meta:
        model = User
        fields = ("email", "pen_name", "birth_date")
        widgets = {"birth_date": _birth_date_input()}

    def __init__(self, *args, **kwargs):
        """Email 改成必填，並套上站內樣式與可編輯的筆名提示文字。"""
        super().__init__(*args, **kwargs)
        self.fields["email"].required = True
        for name, field in self.fields.items():
            field.widget.attrs.update({"class": "input"})
            field.label = site_text(f"account.{name}")
        self.fields["pen_name"].help_text = site_text("auth.pen_name_help")
        self.fields["pen_name"].widget.attrs["placeholder"] = site_text("account.pen_name_ph")
        self.fields["birth_date"].help_text = site_text("account.birth_date_help")
        self.fields["birth_date"].disabled = bool(self.instance.birth_date)
        _limit_to_today(self.fields["birth_date"])

    def clean_email(self):
        """同樣轉小寫比對，但要排除自己——不然改別的欄位會被自己的 Email 擋下來。"""
        email = self.cleaned_data["email"].strip().lower()
        taken = User.objects.filter(email__iexact=email).exclude(pk=self.instance.pk).exists()
        if taken:
            raise forms.ValidationError(site_text("account.email_taken"))
        return email


class _PasswordOnlySaveMixin:
    """前台及後台改密碼都只保存密碼，不寫回讀取會員時的其他舊欄位。"""

    def save(self, commit=True):
        """沿用 Django 的設定／停用密碼行為，保留 commit=False 不寫入的契約。"""
        user = super().save(commit=False)
        if commit:
            user.save(update_fields=["password"])
        return user


class InkAdminPasswordChangeForm(_PasswordOnlySaveMixin, AdminPasswordChangeForm):
    """後台設定或停用會員密碼，不覆寫其他請求更新的錢包與會員資料。"""


@sensitive_variables("password")
def _check_current_password(user, password, error_text):
    """登入後的密碼確認共用會員計數；不影響一般登入或備援找回。"""
    identifier = str(user.pk)
    if is_blocked("confirm_password", identifier=identifier):
        raise forms.ValidationError(site_text("auth.too_many_attempts"), code="throttled")
    # 只讀取登入時的密碼快照，不在確認流程自動升級雜湊並覆蓋並行的改密碼請求。
    if not check_password(password, user.password):
        record_failure("confirm_password", identifier=identifier)
        raise forms.ValidationError(site_text(error_text), code="password_incorrect")
    clear_failures("confirm_password", identifier=identifier)
    return password


class InkPasswordChangeForm(EditableFormCopyMixin, _PasswordOnlySaveMixin, PasswordChangeForm):
    """會員中心：修改密碼，限制舊密碼驗證次數，沿用 Django 的強度檢查。"""

    def __init__(self, *args, **kwargs):
        """設定樣式與執行期文案；舊密碼驗證與強度檢查全部沿用 Django。"""
        super().__init__(*args, **kwargs)
        # 會員中心先呈現帳號總覽；不要被 Django 的舊密碼 autofocus 捲到頁面中段。
        self.fields["old_password"].widget.attrs.pop("autofocus", None)
        for field in self.fields.values():
            field.widget.attrs.update({"class": "input"})
        for name, key in {
            "old_password": "account.old_password", "new_password1": "account.new_password",
            "new_password2": "account.new_password_confirm",
        }.items():
            self.fields[name].label = site_text(key)
        self.fields["new_password1"].help_text = password_help_text()
        self.fields["new_password2"].help_text = site_text("auth.password_confirm_help")

    def clean_old_password(self):
        return _check_current_password(self.user, self.cleaned_data["old_password"], "auth.password_incorrect")


class DeactivateAccountForm(forms.Form):
    """停用帳號：要再輸入一次密碼並明確勾選，避免誤觸或借用登入狀態的人代為停用。"""

    password = forms.CharField(strip=False, widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}))
    confirm = forms.BooleanField(required=False)

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.fields["password"].label = site_text("account.deactivate_password")
        self.fields["confirm"].label = site_text("account.deactivate_confirm")

    def clean_password(self):
        return _check_current_password(self.user, self.cleaned_data["password"], "account.deactivate_wrong_password")

    def clean_confirm(self):
        if not self.cleaned_data.get("confirm"):
            raise forms.ValidationError(site_text("account.deactivate_requires_confirm"))
        return True
