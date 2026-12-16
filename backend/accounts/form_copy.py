"""會員表單共用文案：沿用 Django 驗證，只替換對外顯示的文字。"""

from django.contrib.auth import password_validation
from django.core.exceptions import ValidationError
from django.utils.html import format_html, format_html_join

from core.texts import site_text

ERROR_TEXT_KEYS = {
    "required": "form.required",
    "max_length": "form.max_length",
    "min_length": "form.min_length",
    "invalid": "form.invalid",
    "null_characters_not_allowed": "form.null_character",
    "invalid_login": "auth.login_error",
    "throttled": "auth.too_many_attempts",
    "inactive": "auth.inactive",
    "password_mismatch": "auth.password_mismatch",
    "password_incorrect": "auth.password_incorrect",
    "password_too_short": "auth.password_too_short",
    "password_too_common": "auth.password_too_common",
    "password_entirely_numeric": "auth.password_entirely_numeric",
    "password_too_similar": "auth.password_too_similar",
}
FIELD_ERROR_TEXT_KEYS = {
    ("birth_date", "invalid"): "auth.birth_date_invalid",
    ("birth_date", "birth_date_future"): "auth.birth_date_future",
    ("email", "invalid"): "auth.email_invalid",
    ("username", "invalid"): "auth.username_invalid",
    ("username", "unique"): "auth.username_taken",
}


class EditableFormCopyMixin:
    """錯誤在交給 Django 前替換文案；驗證代碼、參數與欄位歸屬保持原樣。"""

    def add_error(self, field, error):
        error = error if isinstance(error, ValidationError) else ValidationError(error)

        def translated(name, item):
            key = FIELD_ERROR_TEXT_KEYS.get((name, item.code)) or ERROR_TEXT_KEYS.get(item.code)
            if key is None:
                return item
            params = dict(item.params or {})
            if name in self.fields:
                params["field"] = self.fields[name].label
            message = site_text(key, **params)
            # ValidationError 仍會以原 params 做 %-format；可編輯文案中的 % 是純文字。
            if item.params:
                message = message.replace("%", "%%")
            return ValidationError(message, code=item.code, params=item.params)

        if hasattr(error, "error_dict"):
            error = ValidationError({
                name: [translated(name, item) for item in errors]
                for name, errors in error.error_dict.items()
            })
        else:
            error = ValidationError([translated(field, item) for item in error.error_list])
        return super().add_error(field, error)


def password_help_text():
    """依實際啟用的驗證器產生提示；未知擴充驗證器保留自己的說明。"""
    known = {
        password_validation.UserAttributeSimilarityValidator: "auth.password_help_similarity",
        password_validation.MinimumLengthValidator: "auth.password_help_length",
        password_validation.CommonPasswordValidator: "auth.password_help_common",
        password_validation.NumericPasswordValidator: "auth.password_help_numeric",
    }
    texts = []
    for validator in password_validation.get_default_password_validators():
        key = known.get(type(validator))
        texts.append(
            site_text(key, min_length=getattr(validator, "min_length", ""))
            if key else validator.get_help_text()
        )
    if not texts:
        return ""
    return format_html("<ul>{}</ul>", format_html_join("", "<li>{}</li>", ((text,) for text in texts)))
