"""從現有稽核與帳務紀錄產生營運數字。通知只包含指標和值，不附使用者內容。"""
import json
from datetime import timedelta
from smtplib import SMTPException

from django.apps import apps
from django.conf import settings
from django.core.mail import send_mail
from django.core.management.base import BaseCommand, CommandError

from audit.models import ActivityLog
from audit.services import log_event
from core.operations import operations_report
from ops.metrics import health, last_sample

NOTICE_ACTION = "operations.alert_sent"


class Command(BaseCommand):
    help = "查看營運指標及異常，預設不寄信，也不修改訂單或點數。"

    def add_arguments(self, parser):
        parser.add_argument("--hours", type=int, default=24, help="資料區間，1 到 168 小時")
        parser.add_argument("--json", action="store_true", help="以 JSON 輸出")
        parser.add_argument("--notify", action="store_true", help="寄送異常摘要給 DJANGO_ADMINS")
        parser.add_argument("--fail-on-alert", action="store_true", help="有異常時以非零狀態結束")

    def handle(self, *args, **options):
        hours = options["hours"]
        if not 1 <= hours <= 168:
            raise CommandError("--hours 必須介於 1 和 168。")
        report = operations_report(lambda label: apps.get_model(label).objects.all(), hours=hours)
        report["sections"].append(health(last_sample(), report["generated_at"]))
        metrics = [item for section in report["sections"] for item in section["metrics"]]
        alerts = {item["key"]: item for item in metrics if item["alert"]}
        if options["json"]:
            self.stdout.write(json.dumps({
                "generated_at": report["generated_at"].isoformat(), "hours": hours,
                "metrics": {item["key"]: item["value"] for item in metrics},
                "alerts": list(alerts),
            }, ensure_ascii=False))
        else:
            self.stdout.write(f"近 {hours} 小時營運指標")
            for section in report["sections"]:
                self.stdout.write(section["title"])
                for item in section["metrics"]:
                    value = item["value"] if item["value"] is not None else "—"
                    self.stdout.write(f"  {'! ' if item['alert'] else ''}{item['label']}  {value} {item['unit']}")
        if alerts and options["notify"]:
            self._notify(alerts, report["generated_at"], hours)
        if alerts and options["fail_on_alert"]:
            raise CommandError("需留意的指標有 " + "、".join(item["label"] for item in alerts.values()))

    def _notify(self, alerts, now, hours):
        if not settings.ADMINS or not settings.EMAIL_HOST:
            self.stderr.write("未設定 DJANGO_ADMINS 或 TEXERE_EMAIL_HOST，異常僅記錄在指令輸出。")
            return
        # 跨排程行程去重。新種類的告警不受先前通知影響，新增待處理訂單也立即提醒。
        sent = ActivityLog.objects.filter(
            source=ActivityLog.Source.SYSTEM, action=NOTICE_ACTION, succeeded=True,
            created_at__range=(now - timedelta(hours=6), now),
        ).values_list("details", flat=True)
        recent = {}
        for data in sent:
            for key, value in data.get("metrics", {}).items():
                recent.setdefault(key, value)
        due = {
            key: item for key, item in alerts.items()
            if key not in recent or (key == "payment_review" and item["value"] > recent[key])
        }
        if not due:
            return
        body = [
            f"近 {hours} 小時的監測發現下列異常。請至 /admin/ 營運總覽核對。",
            *(f"{item['label']}  {item['value']} {item['unit']}" for item in due.values()),
        ]
        try:
            delivered = send_mail(
                "綴章營運異常提醒", "\n".join(body), settings.SERVER_EMAIL,
                [address for _, address in settings.ADMINS], fail_silently=False,
            )
        except (SMTPException, OSError) as exc:
            raise CommandError("異常通知寄送失敗，請檢查 SMTP 設定。") from exc
        if not delivered:
            raise CommandError("異常通知未送出。")
        log_event(
            action=NOTICE_ACTION, description="已寄出營運異常摘要", category=ActivityLog.Category.SYSTEM,
            details={"metrics": {key: item["value"] for key, item in due.items()}},
        )
