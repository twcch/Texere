"""主機與會員彙總在背景統計，後台只讀最近結果。"""
from datetime import timedelta
from pathlib import Path

import psutil
from django.apps import apps
from django.conf import settings
from django.db.models import Count, Q, Sum
from django.utils import timezone

from accounts.models import User
from audit.models import ActivityLog
from core.operations import _metric, _section, operations_report
from payments.models import PaymentOrder

from .models import MailJob, Snapshot

MIB = 1024 ** 2


def _size(path):
    try:
        return round(Path(path).stat().st_size / MIB, 2)
    except FileNotFoundError:
        return 0


def measure(now):
    name = str(settings.DATABASES["default"]["NAME"])
    disk = psutil.disk_usage(str(Path(name).parent))
    ram = psutil.virtual_memory()
    size = _size(name)
    previous = Snapshot.objects.filter(measured_at__lte=now - timedelta(days=1)).order_by("-measured_at").first()
    today = timezone.localtime(now).replace(hour=0, minute=0, second=0, microsecond=0)
    joined = User.objects.filter(date_joined__gte=today - timedelta(days=7), date_joined__lt=today - timedelta(days=6))
    active = ActivityLog.objects.filter(
        created_at__range=(today, now), succeeded=True, source__in=("web", "api"),
    ).values("actor_id")
    retention = joined.aggregate(cohort=Count("pk"), returned=Count("pk", filter=Q(pk__in=active)))
    orders = PaymentOrder.objects.filter(environment="production", simulate_paid=False).aggregate(
        revenue=Sum("amount_twd", filter=Q(status="paid", paid_at__range=(today, now)), default=0),
        failures=Count("pk", filter=Q(status="failed", created_at__range=(today, now))),
    )
    report = operations_report(lambda label: apps.get_model(label).objects.all(), now=now)
    return {
        "cpu": psutil.cpu_percent(interval=.12), "ram": ram.percent, "disk": disk.percent,
        "free_mib": disk.free // MIB, "db": size, "wal": _size(name + "-wal"),
        "growth": round(size - previous.report["db"], 2) if previous else None,
        "retention": round(retention["returned"] * 100 / retention["cohort"], 1) if retention["cohort"] else None,
        **orders, **retention, "sections": report["sections"],
    }


def save_sample():
    now = timezone.now()
    # SMTP 工作每分鐘執行，整站統計留給每五分鐘的第一輪。
    bucket = now.replace(minute=now.minute // 5 * 5, second=0, microsecond=0)
    if Snapshot.objects.filter(pk=bucket).exists():
        return
    Snapshot.objects.get_or_create(pk=bucket, defaults={"report": measure(now)})
    Snapshot.objects.filter(measured_at__lt=now - timedelta(days=8)).delete()


def last_sample():
    return Snapshot.objects.order_by("-measured_at").first()


def health(sample, now):
    metrics = []
    if sample:
        data = sample.report
        metrics.extend((
            _metric("snapshot_stale", "統計距今", int((now - sample.pk).total_seconds() // 60), "分鐘",
                    alert=sample.pk < now - timedelta(minutes=15)),
            _metric("disk_pct", "磁碟已用", data["disk"], "%", alert=data["disk"] >= 90),
            _metric("ram_pct", "記憶體已用", data["ram"], "%", alert=data["ram"] >= 95),
            _metric("wal_mib", "SQLite WAL", data["wal"], "MiB", alert=data["wal"] >= 256),
        ))
    mail = MailJob.objects.aggregate(
        failed_total=Count("pk", filter=Q(failed=True)),
        late=Count("pk", filter=Q(failed=False, created_at__lte=now - timedelta(minutes=15))),
        pending=Count("pk", filter=Q(failed=False)),
    )
    metrics.extend((
        _metric("mail_pending", "通知待寄", mail["pending"]),
        _metric("mail_late", "待寄超過 15 分鐘", mail["late"], alert=mail["late"]),
        _metric("mail_failed", "通知失敗", mail["failed_total"], alert=mail["failed_total"]),
    ))
    return _section("主機與背景工作", "背景統計每五分鐘更新一次。待寄通知最多保留一天。", *metrics)
