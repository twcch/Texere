"""正式部署前的設定檢查。只讀設定，不連線、不顯示祕密或使用者輸入。"""
import re
from ipaddress import IPv4Address

from django.conf import settings
from django.core.checks import Error, Tags, register

_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", re.IGNORECASE | re.ASCII)
_ORIGIN = re.compile(r"https://([^:/?#@\s]+)(?::([0-9]{1,5}))?")
_LOCAL = {"localhost", "127.0.0.1"}


def _explicit_host(host):
    # 與部署入口一致，只接受完整主機名或 IPv4，不能含萬用字元、路徑與埠號。
    if not host or len(host) > 253:
        return False
    if re.fullmatch(r"[0-9.]+", host):
        try:
            ip = IPv4Address(host)
        except ValueError:
            return False
        return not ip.is_unspecified and (not ip.is_loopback or host in _LOCAL)
    return all(_LABEL.fullmatch(label) for label in host.split("."))


def _origin_host(origin):
    match = _ORIGIN.fullmatch(origin)
    if not match or (match[2] and not 1 <= int(match[2]) <= 65535):
        return None
    return match[1].lower() if _explicit_host(match[1]) else None


@register(Tags.security, deploy=True)
def production_settings(app_configs, **kwargs):
    errors = []
    hosts = {h.lower() for h in settings.ALLOWED_HOSTS}
    public_hosts = hosts - _LOCAL
    if not public_hosts or not all(_explicit_host(host) for host in hosts):
        errors.append(Error(
            "DJANGO_ALLOWED_HOSTS 必須明列站台網域或 IPv4，不能只有本機、使用萬用字元或前置點。",
            id="texere.E001",
        ))
    if any(not _origin_host(origin) for origin in settings.CSRF_TRUSTED_ORIGINS):
        errors.append(Error(
            "DJANGO_CSRF_TRUSTED_ORIGINS 只接受明確的 HTTPS 來源，不含路徑或萬用字元。",
            id="texere.E002",
        ))
    if settings.TEXERE_PUBLIC_BASE_URL and _origin_host(settings.TEXERE_PUBLIC_BASE_URL) not in public_hosts:
        errors.append(Error(
            "TEXERE_PUBLIC_BASE_URL 必須使用 HTTPS，且主機須列在 DJANGO_ALLOWED_HOSTS。",
            id="texere.E003",
        ))
    if settings.ECPAY_ENABLED:
        if settings.ECPAY_ENVIRONMENT != "production" or settings.ECPAY_ACCEPT_SIMULATED_PAYMENTS:
            errors.append(Error(
                "正式部署不可使用測試金流。請設定 TEXERE_ECPAY_ENV=production 或關閉收款。",
                id="texere.E004",
            ))
        if settings.ECPAY_CALLBACK_BASE_URL and _origin_host(settings.ECPAY_CALLBACK_BASE_URL) not in public_hosts:
            errors.append(Error(
                "TEXERE_ECPAY_CALLBACK_BASE_URL 必須是本站允許的 HTTPS 來源。",
                id="texere.E005",
            ))
    if settings.EMAIL_HOST and (
        (settings.EMAIL_USE_SSL and settings.EMAIL_USE_TLS)
        or (settings.EMAIL_HOST_PASSWORD and not (settings.EMAIL_USE_SSL or settings.EMAIL_USE_TLS))
    ):
        errors.append(Error(
            "SMTP 的 TLS 與 SSL 不可同時啟用，使用密碼時必須啟用其中一項。",
            id="texere.E006",
        ))
    if min(settings.AI_MAX_CONCURRENT_GENERATIONS, settings.AI_MAX_CONCURRENT_GENERATIONS_PER_USER) < 0:
        errors.append(Error(
            "TEXERE_AI_MAX_CONCURRENT 與 TEXERE_AI_MAX_CONCURRENT_PER_USER 不可為負數。",
            id="texere.E007",
        ))
    return errors
