"""郵件管道：驗證信、安全通知與每日摘要。

寄信永遠是「盡力而為」：沒有設定 SMTP 就安靜略過，SMTP 失敗只記 log，
註冊、改密碼、停用這些主流程不因寄不出信而失敗。信件內容只用文案與連結，不複製作品正文。
"""
import logging

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import signing
from django.core.cache import cache
from django.core.mail import send_mail
from django.urls import reverse
from django.utils import timezone

from core.models import SiteConfiguration
from core.texts import site_text

logger = logging.getLogger(__name__)

VERIFY_SALT = "accounts.email-verification"
VERIFY_MAX_AGE = 60 * 60 * 24 * 3
RESEND_THROTTLE_SECONDS = 120


def email_enabled() -> bool:
    return bool(getattr(settings, "EMAIL_ENABLED", False))


def public_base_url(request=None) -> str:
    """信件裡的絕對網址：優先用正式來源設定，其次是這次請求驗證過的 Host。"""
    base = (getattr(settings, "TEXERE_PUBLIC_BASE_URL", "") or "").rstrip("/")
    if base:
        return base
    if request is not None:
        return request.build_absolute_uri("/").rstrip("/")
    return ""


def _site_name() -> str:
    return SiteConfiguration.get().site_name


def _deliver(user, subject, body) -> bool:
    if not email_enabled() or not (user.email or "").strip():
        return False
    try:
        send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [user.email], fail_silently=False)
    except Exception:  # noqa: BLE001 - 寄信失敗不能讓主流程失敗
        logger.exception("Unable to send email to user %s", user.pk)
        return False
    return True


def make_email_token(user) -> str:
    """綁定會員與當時的信箱：改信箱後舊連結自然失效。"""
    return signing.TimestampSigner(salt=VERIFY_SALT).sign_object({"u": user.pk, "e": (user.email or "").lower()})


def verify_email_token(token):
    """回傳連結對應的會員；過期、竄改、信箱已改或帳號停用都回 None。"""
    try:
        payload = signing.TimestampSigner(salt=VERIFY_SALT).unsign_object(token, max_age=VERIFY_MAX_AGE)
    except (signing.BadSignature, signing.SignatureExpired, ValueError, TypeError):
        return None
    if not isinstance(payload, dict):
        return None
    user = get_user_model().objects.filter(pk=payload.get("u"), is_active=True).first()
    if user is None or (user.email or "").lower() != payload.get("e") or not user.email:
        return None
    return user


def mark_email_verified(user) -> bool:
    """只在信箱仍是驗證時那一個的情況下寫入時間；條件式更新避免覆蓋同時改掉的新信箱。"""
    changed = get_user_model().objects.filter(pk=user.pk, email__iexact=user.email).update(email_verified_at=timezone.now())
    return bool(changed)


def send_verification_email(user, *, base_url: str):
    """寄驗證信，回傳 token；郵件未啟用或沒有信箱時回 None。"""
    if not email_enabled() or not (user.email or "").strip():
        return None
    token = make_email_token(user)
    url = base_url.rstrip("/") + reverse("accounts:verify_email", args=[token])
    site = _site_name()
    sent = _deliver(
        user,
        site_text("email.verify_subject", site=site),
        site_text("email.verify_body", site=site, username=user.author_name, url=url),
    )
    return token if sent else None


def claim_resend_slot(user) -> bool:
    return bool(cache.add(f"accounts.verify-resend:{user.pk}", 1, RESEND_THROTTLE_SECONDS))


SECURITY_KINDS = ("password_changed", "password_recovered", "account_deactivated")


def send_security_notice(user, kind: str) -> bool:
    """帳號安全事件通知；寄給帳號目前的信箱，不以驗證狀態為條件。"""
    if kind not in SECURITY_KINDS:
        raise ValueError(f"unknown security notice: {kind}")
    site = _site_name()
    return _deliver(
        user,
        site_text(f"email.security_subject_{kind}", site=site),
        site_text(f"email.security_body_{kind}", site=site, username=user.author_name),
    )


def send_digest(user, unread: int, *, base_url: str) -> bool:
    """每日摘要只寄筆數與收件匣連結。"""
    site = _site_name()
    url = base_url.rstrip("/") + reverse("books:inbox")
    return _deliver(
        user,
        site_text("email.digest_subject", site=site, n=unread),
        site_text("email.digest_body", site=site, username=user.author_name, n=unread, url=url),
    )
