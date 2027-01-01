"""會員通知。交易內只寫入加密待寄資料，SMTP 由背景程序處理。"""
import base64
import json
import logging
from datetime import timedelta

from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from ops.models import MailJob

logger = logging.getLogger(__name__)
MAX_ATTEMPTS = 5


def _cipher():
    kdf = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=b"texere/notifications/v1")
    return Fernet(base64.urlsafe_b64encode(kdf.derive(settings.SECRET_KEY.encode())))


@sensitive_variables()
def deliver_mail(subject, body, recipient):
    if not settings.EMAIL_ENABLED or not recipient:
        return False
    try:
        if not settings.BACKGROUND_MAIL:
            return bool(send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [recipient]))
        data = json.dumps([subject, body, recipient], ensure_ascii=False).encode()
        # 在呼叫者使用 atomic 時建立 savepoint。若主交易回滾，通知也會一併取消。
        with transaction.atomic():
            MailJob.objects.create(payload=_cipher().encrypt(data))
        return True
    except Exception:
        logger.exception("Notification delivery or enqueue failed")
        return False


@sensitive_variables()
def drain_mail(limit=30):
    """短交易領件。寄送程序中斷時由下輪逾時重領，SMTP 在交易外執行。"""
    sent = errors = 0
    now = timezone.now()
    MailJob.objects.filter(created_at__lt=now - timedelta(days=1)).delete()
    if not settings.EMAIL_ENABLED:
        return sent, errors
    for _ in range(limit):
        now = timezone.now()
        with transaction.atomic():
            job = MailJob.objects.filter(failed=False, due__lte=now).order_by("due", "pk").first()
            if not job:
                break
            job.due = now + timedelta(minutes=5)
            job.attempts += 1
            job.save(update_fields=("due", "attempts"))
        claim = MailJob.objects.filter(pk=job.pk, attempts=job.attempts)
        try:
            subject, body, recipient = json.loads(_cipher().decrypt(bytes(job.payload)))
            if not send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [recipient]):
                raise RuntimeError("No message sent")
        except Exception:
            logger.exception("Unable to deliver queued notification")
            errors += 1
            if job.attempts >= MAX_ATTEMPTS:
                claim.update(failed=True, payload=b"")
            else:
                claim.update(due=timezone.now() + timedelta(minutes=2 ** (job.attempts - 1)))
        else:
            claim.delete()
            sent += 1
    return sent, errors
