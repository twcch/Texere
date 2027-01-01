"""備援碼設定與找回表單，錯誤訊息不透露帳號／碼是否存在。"""
from django import forms
from django.contrib.auth import password_validation
from django.core.exceptions import ValidationError

from core.texts import site_text

from .form_copy import EditableFormCopyMixin, password_help_text
from .models import User


class RecoverySetupForm(EditableFormCopyMixin, forms.Form):
    password = forms.CharField(strip=False, widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["password"].label = site_text("account.old_password")
        self.fields["password"].widget.attrs["class"] = "input"


class RecoveryForm(EditableFormCopyMixin, forms.Form):
    username = forms.CharField(max_length=150)
    recovery_code = forms.CharField(
        max_length=100, widget=forms.PasswordInput(attrs={"autocomplete": "off", "spellcheck": "false"}),
    )
    new_password1 = forms.CharField(strip=False, widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}))
    new_password2 = forms.CharField(strip=False, widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field, key in [("username", "auth.username"), ("recovery_code", "recovery.code"),
                           ("new_password1", "account.new_password"), ("new_password2", "account.new_password_confirm")]:
            self.fields[field].label = site_text(key)
            self.fields[field].widget.attrs["class"] = "input"
        self.fields["username"].widget.attrs["autocomplete"] = "username"
        self.fields["new_password1"].help_text = password_help_text()

    def clean(self):
        data = super().clean()
        first, second = data.get("new_password1"), data.get("new_password2")
        if first and second and first != second:
            self.add_error("new_password2", ValidationError(site_text("auth.password_mismatch"), code="password_mismatch"))
        if first:
            # 不依查到的帳號回傳不同強度訊息，避免以表單驗證探測會員。
            try:
                password_validation.validate_password(first, User(username=data.get("username", "")))
            except ValidationError as error:
                self.add_error("new_password1", error)
        return data
