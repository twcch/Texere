"""每日核帳與成本警示，預設只讀本地資料，不連外、不寄信。"""
import json
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from smtplib import SMTPException

import requests
from django.conf import settings
from django.core.mail import send_mail
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from finops.models import DailyReport, Policy, ProviderUse
from finops.reports import ledger_mismatches, report


@sensitive_variables()
def _balance():
    """獨立查詢金鑰只能送至官方 credits 端點。查詢錯誤不帶回原始例外、標頭或回應。"""
    try:
        response = requests.get(
            "https://openrouter.ai/api/v1/credits",
            headers={"Authorization": f"Bearer {settings.OPENROUTER_BALANCE_KEY}"},
            timeout=(3, 7), allow_redirects=False,
        )
        if response.status_code == 200:
            data = response.json()["data"]
            purchased = Decimal(str(data["total_credits"]))
            used = Decimal(str(data["total_usage"]))
            if all(amount.is_finite() and 0 <= amount < 10**12 for amount in (purchased, used)):
                return purchased - used
    except (InvalidOperation, ValueError, TypeError, KeyError, requests.RequestException):
        pass
    return None


def _check_balance(summary):
    limit = Policy.current().low_balance_usd
    if limit is None:
        return
    value = _balance() if settings.OPENROUTER_BALANCE_KEY else None
    if value is None:
        summary["alerts"]["balance_error"] = "無法取得 OpenRouter 帳戶餘額，請檢查查詢金鑰和權限"
        return
    summary["balance_usd"] = format(value, "f")
    if value < limit:
        summary["alerts"]["low_balance"] = "OpenRouter 可用餘額低於設定門檻"


class Command(BaseCommand):
    help = "核對模型成本、免費點數與帳本。預設只讀，不會修改會員餘額。"

    def add_arguments(self, parser):
        parser.add_argument("--scheduled", action="store_true", help="更新日報，每日核帳，依門檻查詢餘額")
        parser.add_argument("--ledger", action="store_true", help="立即核帳，另列前 50 位異常會員 ID")
        parser.add_argument("--notify", action="store_true", help="有異常時寄送管理員摘要（須搭配 --scheduled）")
        parser.add_argument("--json", action="store_true", help="以 JSON 輸出")
        parser.add_argument("--fail-on-alert", action="store_true", help="有異常時以非零狀態結束")

    def handle(self, *args, **options):
        scheduled = options["scheduled"]
        if options["notify"] and not scheduled:
            raise CommandError("寄送警示需搭配 --scheduled。")
        now = timezone.now()
        day = timezone.localdate(now)
        summary = report(day)
        alerts = summary["alerts"]
        row = DailyReport.objects.filter(day=day).first()
        if scheduled:
            if row is None:
                row, _ = DailyReport.objects.get_or_create(day=day)
            _check_balance(summary)
            # 跨午夜的串流仍會更新前一日成本。保留第一次收盤結果，之後有晚到結算時再刷新。
            previous = DailyReport.objects.filter(day=day - timedelta(days=1)).first()
            if previous and (
                not previous.updated_at or timezone.localdate(previous.updated_at) < day
                or ProviderUse.objects.filter(day=previous.day, finished_at__gt=previous.updated_at).exists()
            ):
                closed = report(previous.day)
                previous.snapshot = {**closed, "balance_usd": previous.snapshot.get("balance_usd")}
                previous.updated_at = now
                previous.save(update_fields=["snapshot", "updated_at"])
                if closed["alerts"] and options["notify"]:
                    self.notify(previous, closed["alerts"], now)

        needs_check = options["ledger"] or (scheduled and not row.checked_at)
        if needs_check:
            mismatches = ledger_mismatches()
            count = mismatches.count()
            if scheduled:
                row.checked_at, row.mismatches = now, count
        else:
            count = row.mismatches if row else None
        summary["mismatches"] = count
        if count:
            alerts["ledger"] = f"{count} 位會員的帳本與餘額不符，請人工核對"
        summary["alert_count"] = len(alerts)
        if scheduled:
            row.snapshot, row.updated_at = summary.copy(), now
            fields = ["snapshot", "updated_at"]
            if needs_check:
                fields += ["checked_at", "mismatches"]
            row.save(update_fields=fields)
        if options["ledger"]:
            summary["mismatch_ids"] = list(mismatches.values_list("pk", flat=True)[:50])

        if options["json"]:
            self.stdout.write(json.dumps(summary, ensure_ascii=False))
        else:
            self.stdout.write(
                f"{day} 模型請求 {summary['calls']} 次，已回報成本 {summary['actual_usd'] or '—'} USD，"
                f"未回報 {summary['unknown']} 次，已知實扣 {summary['credits']} 點。"
            )
            for warning in alerts.values():
                self.stdout.write(f"! {warning}")
            if options["ledger"]:
                self.stdout.write(f"帳本異常會員（最多 50 位） {summary['mismatch_ids']}")
        if alerts and options["notify"]:
            self.notify(row, alerts, now)
        if alerts and options["fail_on_alert"]:
            raise CommandError("成本與點數風控發現異常，請查閱日報。")

    def notify(self, row, alerts, now):
        if not settings.ADMINS or not settings.EMAIL_HOST:
            self.stderr.write("未設定通知信箱或 SMTP，請查閱風控日報。")
            return
        cutoff = (now - timedelta(hours=6)).timestamp()
        due = {k: v for k, v in alerts.items() if row.notice_log.get(k, 0) <= cutoff}
        if not due:
            return
        try:
            sent = send_mail(
                f"綴章成本與點數提醒 {row.day}", "\n".join(due.values()), settings.SERVER_EMAIL,
                [address for _, address in settings.ADMINS], fail_silently=False,
            )
        except (SMTPException, OSError) as exc:
            raise CommandError("無法寄送成本提醒，請檢查郵件服務。") from exc
        if not sent:
            raise CommandError("成本提醒未送出。")
        row.notice_log.update({key: now.timestamp() for key in due})
        row.save(update_fields=["notice_log"])
