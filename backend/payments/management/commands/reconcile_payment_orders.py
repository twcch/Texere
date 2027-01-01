"""向綠界查詢還在等待付款的訂單，查到已付款就入帳。

付款結果通知是入帳的主要來源，但它可能送不到：本機沒有公開網址、伺服器當時在重啟、
綠界重送四次都失敗……這支指令就是那張網的最後一層。建議用 cron 每 10–30 分鐘跑一次：

    python manage.py reconcile_payment_orders             # 最近 72 小時內還開著的單
    python manage.py reconcile_payment_orders --hours 24
    python manage.py reconcile_payment_orders --dry-run   # 只列出會查哪些單

綠界對查詢頻率很敏感（太快會 403 並封鎖 30 分鐘），所以逐筆之間固定間隔，
被限流就立刻停手。每一輪優先查「最久沒查過」的單、10 分鐘內查過的先跳過，
被放棄的舊單就不會一直佔住名額，讓新的已付款訂單輪不到。
"""
import time
from dataclasses import asdict, dataclass
from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db.models import F, Q
from django.utils import timezone

from audit.models import ActivityLog
from audit.services import log_event
from payments import ecpay
from payments.models import PaymentOrder
from payments.services import (
    QUERY_GLOBAL_INTERVAL_SECONDS,
    PaymentRetryLater,
    query_blocked,
    reconcile_order,
)

# 同一張單兩次補查之間至少隔這麼久（綠界建議付款後約 10 分鐘再查）
REQUERY_AFTER = timedelta(minutes=10)


@dataclass
class _QueryTally:
    """這一輪補查各種結果的筆數。"""

    paid: int = 0
    unchanged: int = 0
    errors: int = 0
    skipped: int = 0


class Command(BaseCommand):
    """`manage.py reconcile_payment_orders`：補查通知沒送到的付款。"""

    help = "向綠界查詢還在等待付款的訂單，已付款的照訂單快照入帳"

    def add_arguments(self, parser):
        """--hours 決定往回查多久；--limit 限制一次最多查幾筆；--dry-run 只列不查。"""
        parser.add_argument("--hours", type=int, default=72, help="查詢多久以內建立的訂單（小時）。")
        parser.add_argument("--limit", type=int, default=100, help="一次最多查幾筆。")
        parser.add_argument("--dry-run", action="store_true", help="只列出會查詢的訂單。")
        parser.add_argument("--scheduled", action="store_true", help="僅在啟用正式金流時對帳，排除新建未滿 10 分鐘的訂單。")

    def handle(self, *args, **options):
        """逐筆查詢，每筆之間間隔超過全站查詢間隔；被綠界限流就停。"""
        scheduled = options["scheduled"]
        if scheduled and (settings.DEBUG or not ecpay.is_enabled() or settings.ECPAY_ENVIRONMENT != "production"):
            self.stdout.write("未啟用正式金流，略過排程對帳。")
            return
        if not ecpay.is_enabled():
            raise CommandError("目前沒有啟用綠界金流（TEXERE_ECPAY_ENABLED）。")
        config = ecpay.EcpayConfig.from_settings()
        if scheduled and config.accept_simulated_payments:
            raise CommandError("正式排程拒絕接受模擬付款。")
        if scheduled and query_blocked():
            self.stdout.write("綠界查詢暫停中，略過本次排程。")
            return
        orders = self._orders_due(config, hours=options["hours"], limit=options["limit"], scheduled=scheduled)
        if options["dry_run"]:
            for order in orders:
                self.stdout.write(
                    f"{order.merchant_trade_no}  {order.get_status_display()}  "
                    f"{order.amount_display}"
                )
            self.stdout.write(f"共 {len(orders)} 筆會被查詢。")
            return

        tally = self._query_in_turn(orders, config, scheduled=scheduled)
        total = tally.paid + tally.unchanged + tally.errors
        tally.skipped = len(orders) - total
        self.stdout.write(
            f"查詢 {total} 筆：入帳 {tally.paid}、未變 {tally.unchanged}、失敗 {tally.errors}、暫緩 {tally.skipped}。"
        )
        if scheduled and orders:
            log_event(
                action="payments.reconciled", description="綠界排程對帳",
                category=ActivityLog.Category.BILLING, succeeded=not tally.errors, details=asdict(tally),
            )
            if tally.errors:
                raise CommandError("部分訂單查詢失敗，將由後續排程重試。")

    def _orders_due(self, config, *, hours, limit, scheduled=False):
        """這一輪要查的單：還開著、屬於目前的特店與環境，最久沒查過的排最前面。"""
        now = timezone.now()
        since = now - timedelta(hours=max(1, hours))
        return list(
            PaymentOrder.objects.filter(
                Q(last_queried_at__isnull=True) | Q(last_queried_at__lt=now - REQUERY_AFTER),
                status__in=PaymentOrder.OPEN_STATUSES,
                created_at__gte=since,
                created_at__lte=now - REQUERY_AFTER if scheduled else now,
                environment=config.environment,
                merchant_id=config.merchant_id,
            )
            .select_related("user")
            .order_by(F("last_queried_at").asc(nulls_first=True), "-created_at")[: max(1, limit)]
        )

    def _query_in_turn(self, orders, config, *, scheduled=False) -> _QueryTally:
        """逐筆向綠界查詢並回報每一筆的結果；被限流就不再往下查。"""
        tally = _QueryTally()
        for index, order in enumerate(orders):
            if index and not query_blocked():   # 暫停期內一張都不會送出，不必逐筆空等
                time.sleep(QUERY_GLOBAL_INTERVAL_SECONDS + 0.5)
            try:
                outcome = reconcile_order(order, config=config, force=not scheduled)
            except ecpay.EcpayError as exc:
                tally.errors += 1
                if not scheduled:
                    self.stderr.write(f"{order.merchant_trade_no}：{exc.message}")
                if exc.code == "rate_limited":
                    self.stderr.write("被綠界限流，停止這一輪查詢。")
                    break
                continue
            except PaymentRetryLater:
                tally.errors += 1
                continue
            if outcome is None:
                continue
            if outcome.credited:
                tally.paid += 1
                if scheduled:
                    continue
                credited = outcome.order
                self.stdout.write(
                    f"{credited.merchant_trade_no}：已付款，入帳 {credited.credits:,} credits。"
                )
            else:
                tally.unchanged += 1
        return tally
