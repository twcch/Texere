"""註冊設定（開放／邀請／禁止）與邀請碼的前台文案。"""
from django.core.cache import cache
from django.db import migrations


TEXTS = {
    "auth.invite_label": (
        "註冊頁：邀請碼欄位",
        "邀請碼",
    ),
    "auth.invite_hint": (
        "註冊頁：邀請碼說明",
        "目前為邀請制，請填入你收到的邀請碼。英文不分大小寫。",
    ),
    "auth.invite_placeholder": (
        "註冊頁：邀請碼提示文字",
        "例如：ABCD-2345",
    ),
    "auth.invite_invalid": (
        "註冊頁：邀請碼不存在",
        "查無這組邀請碼，請確認後再試一次。",
    ),
    "auth.invite_inactive": (
        "註冊頁：邀請碼已停用",
        "這組邀請碼已停用。",
    ),
    "auth.invite_not_started": (
        "註冊頁：邀請碼尚未生效",
        "這組邀請碼還沒開始生效。",
    ),
    "auth.invite_expired": (
        "註冊頁：邀請碼已過期",
        "這組邀請碼已經過期。",
    ),
    "auth.invite_exhausted": (
        "註冊頁：邀請碼已用完",
        "這組邀請碼的使用次數已經用完。",
    ),
    "auth.closed_title": (
        "註冊頁：禁止註冊時的標題",
        "目前暫停註冊",
    ),
    "auth.closed_body": (
        "註冊頁：禁止註冊時的說明",
        "織章目前沒有開放新帳號註冊。已經有帳號的話，可以直接登入。",
    ),
}


def add_texts(apps, schema_editor):
    """補上這次新增的文案。用 get_or_create：既有的 key 不覆寫。"""
    SiteText = apps.get_model("core", "SiteText")
    for key, (description, text) in TEXTS.items():
        SiteText.objects.get_or_create(
            key=key, defaults={"description": description, "text": text},
        )
    cache.delete("core.site_texts")


def remove_texts(apps, schema_editor):
    """倒退：刪掉這次新增的文案。"""
    SiteText = apps.get_model("core", "SiteText")
    SiteText.objects.filter(key__in=TEXTS).delete()
    cache.delete("core.site_texts")


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0017_registration_mode"),
    ]

    operations = [
        migrations.RunPython(add_texts, remove_texts),
    ]
