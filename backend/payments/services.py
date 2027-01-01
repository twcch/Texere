"""金流的業務規則：開單、套用綠界的付款結果、主動對帳。

credit 禮包訂單付款成功後，帶著下單快照走 accounts.services.purchase_support_pack 入帳。
這裡負責它的前置條件——
**錢確定收到了**。「確定」只有三種來源，而且全部都要先驗過 CheckMacValue：

1. 綠界伺服器的付款結果通知（ReturnURL）——權威來源；
2. 付款後瀏覽器被導回來時帶的結果（OrderResultURL）——同一組簽章，綠界之外的人偽造不出來；
3. 我們主動向綠界查詢（QueryTradeInfo）——伺服器對伺服器，本機沒有公開網址時靠它補上。

三條路可能同時抵達、也可能重複抵達，所以 apply_payment_result 必須冪等：
一張訂單不論被套用幾次，最多入帳一次。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

from django.core.cache import caches
from django.db import OperationalError, transaction
from django.utils import timezone

from accounts.models import SupportPack
from accounts.services import (
    PurchaseTerms,
    SupportPackPurchaseError,
    purchase_error,
    purchase_support_pack,
    require_member,
    support_pack_id,
)
from core.dates import current_time
from core.db_errors import is_lock_conflict
from core.task_return import resolve_return_task
from core.texts import site_text

from . import ecpay
from .models import PaymentOrder

logger = logging.getLogger(__name__)

# 主動查詢的節流：同一張單至少隔這麼久才再問一次；整個站也有一道全域間隔，
# 因為綠界對「查太快」的處罰是 HTTP 403 加封鎖 30 分鐘，封的是整台伺服器。
# 狀態放在跨行程的 payments 快取（見 settings.CACHES）：網站與排程指令是不同行程，
# 放在各自的記憶體裡就互相看不到對方剛查過、或已經被封鎖。
QUERY_MIN_INTERVAL = timedelta(seconds=30)
QUERY_GLOBAL_INTERVAL_SECONDS = 2
QUERY_BLOCKED_SECONDS = 30 * 60
QUERY_GLOBAL_KEY = "payments.ecpay.last_query"
QUERY_BLOCKED_KEY = "payments.ecpay.blocked_until"
# 舊制儲值單付款成功時的待人工處理原因。
RETIRED_TOPUP_CODE = "coin_topup_retired"


class PaymentRetryLater(Exception):
    """暫時性的失敗（資料庫忙碌、併發搶輸）：什麼都沒改，晚點再送一次就好。

    付款通知遇到這個要回非 1|OK，讓綠界照它的規則重送，而不是當成已處理。
    """


class _AlreadySettled(Exception):
    """訂單在這一條處理到一半時，已經被另一條通知定案了。"""


@dataclass(frozen=True)
class PaymentOutcome:
    """套用一次付款結果之後的結論，給 view 決定回什麼、給稽核記什麼。"""

    order: PaymentOrder
    code: str
    changed: bool

    @property
    def credited(self) -> bool:
        """這一次是不是真的入帳了（重複通知不算）。"""
        return self.code == "paid" and self.changed


def _parse_ecpay_datetime(value: str):
    """綠界的時間是當地時間 yyyy/MM/dd HH:mm:ss；空的、看不懂或不合理就回 None。

    付款失敗時綠界會把 PaymentDate 填成 .NET 的最小值 `0001/01/01 00:00:00`：
    照台灣時間換算成 UTC 會跑到西元 1 年之前，寫進資料庫時直接 OverflowError。
    綠界不可能有 2000 年以前的交易，這種值一律當成「沒有付款時間」。
    """
    try:
        parsed = datetime.strptime(str(value or "").strip(), "%Y/%m/%d %H:%M:%S")
    except ValueError:
        return None
    if parsed.year < 2000:
        return None
    return timezone.make_aware(parsed, timezone.get_current_timezone())


def _as_int(value):
    """綠界的金額是字串；轉不成整數就回 None，交給呼叫端當成不符。"""
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def create_order(*, user, support_pack, config: ecpay.EcpayConfig, at=None, return_task="") -> PaymentOrder:
    """以禮包當下的名稱、credits 與售價開一張現金訂單；開單不改變任何餘額。

    購買資格（販售窗、回購間隔、終身限購）開單時先檢查一次；付款確認入帳時再依下單快照檢查一次，
    付款前資格就變了（例如同時開了兩張單又都付款）的那張會停在待人工處理，不重複入帳。
    """
    require_member(user)
    pack_id = support_pack_id(support_pack)
    at = current_time(at)
    pack = SupportPack.objects.filter(pk=pack_id).first()
    if pack is None:
        raise SupportPackPurchaseError.for_code("not_found")
    status = pack.purchase_status(user, at)
    if not status["can_purchase"]:
        raise purchase_error(status)
    if not pack.price_twd:
        # 免費禮包直接領取，不經金流；走到這裡代表呼叫端選錯入口。
        raise SupportPackPurchaseError.for_code("free_pack")
    task = resolve_return_task(user, return_task)
    return PaymentOrder.objects.create(
        user=user,
        kind=PaymentOrder.Kind.SUPPORT_PACK,
        support_pack=pack,
        support_pack_name=pack.name,
        credits=pack.credits,
        amount_twd=pack.price_twd,
        environment=config.environment,
        merchant_id=config.merchant_id,
        return_task=task.token if task else "",
        created_at=at,
    )


def checkout_form(order: PaymentOrder, config: ecpay.EcpayConfig, *, site_name: str, urls: dict) -> dict:
    """付款頁要自動送出的表單：目的地與全部欄位（含 CheckMacValue）。"""
    return {
        "action": config.checkout_url,
        "fields": ecpay.checkout_params(
            config,
            merchant_trade_no=order.merchant_trade_no,
            trade_date=order.created_at,
            amount=order.amount_twd,
            item_name=site_text("payment.item_name", site_name=site_name, pack=order.support_pack_name),
            trade_desc=site_text("payment.trade_desc", site_name=site_name),
            return_url=urls["return_url"],
            order_result_url=urls["order_result_url"],
            client_back_url=urls.get("client_back_url", ""),
            payment_info_url=urls.get("payment_info_url", ""),
        ),
    }


def _payment_fields(fields: dict) -> dict:
    """從綠界的欄位整理出要寫回訂單的那幾個。"""
    return {
        "ecpay_trade_no": str(fields.get("TradeNo", "") or "")[:20],
        "payment_type": str(fields.get("PaymentType", "") or "")[:40],
        "payment_date": _parse_ecpay_datetime(fields.get("PaymentDate", "")),
        "rtn_code": str(fields.get("RtnCode", fields.get("TradeStatus", "")) or "")[:20],
        "rtn_msg": str(fields.get("RtnMsg", "") or "")[:200],
    }


def _settle(order: PaymentOrder, *, status: str, failure_code: str = "", **fields) -> bool:
    """把一張還開著的訂單推進到下一個狀態（CAS）。

    條件是「狀態還停在 pending／failed」：兩條通知同時抵達時只有一條推得動，
    另一條更新到 0 列，呼叫端據此知道已經有人處理過了。
    """
    now = timezone.now()
    updated = PaymentOrder.objects.filter(
        pk=order.pk, status__in=PaymentOrder.OPEN_STATUSES,
    ).update(status=status, failure_code=failure_code, updated_at=now, **fields)
    return bool(updated)


def _reloaded(order: PaymentOrder, *, changed: bool) -> PaymentOutcome:
    """寫入之後重讀訂單，以它現在的狀態當這一次的結論。"""
    order.refresh_from_db()
    return PaymentOutcome(order, order.status, changed=changed)


def _credit_order(order: PaymentOrder, at):
    """照訂單下單當下的快照入帳，回傳購買紀錄；不能入帳時擲 SupportPackPurchaseError。"""
    if order.kind != PaymentOrder.Kind.SUPPORT_PACK:
        # 舊制儲值已停用：錢確實收到了，但沒有可入帳的項目，交給人工退款或補發，絕不自動入帳。
        raise SupportPackPurchaseError(RETIRED_TOPUP_CODE, "")
    terms = PurchaseTerms(
        name=order.support_pack_name,
        credits=order.credits,
        price_twd=order.amount_twd,
        action=site_text(
            "tx.payment_purchase", pack=order.support_pack_name, order=order.merchant_trade_no,
        ),
    )
    return purchase_support_pack(
        user=order.user, support_pack=order.support_pack_id, at=at, terms=terms,
    )


def _grant(order: PaymentOrder, fields: dict, at) -> PaymentOutcome:
    """已確認付款成功：入帳並把訂單推進到已付款；不能入帳就轉待人工處理。"""
    payment = _payment_fields(fields)
    try:
        with transaction.atomic():
            purchase = _credit_order(order, at)
            # 購買紀錄與訂單狀態同一個 savepoint：訂單推不動（別條通知搶先了），
            # 剛剛那筆入帳整個撤回，不會多出一份點數。
            paid = _settle(
                order, status=PaymentOrder.Status.PAID, paid_at=at, purchase=purchase, **payment,
            )
            if not paid:
                raise _AlreadySettled
    except _AlreadySettled:
        return _reloaded(order, changed=False)
    except SupportPackPurchaseError as exc:
        if exc.code == "purchase_conflict":
            # 資料庫忙碌或併發搶輸：什麼都沒寫進去，讓通知重送再來一次
            raise PaymentRetryLater(exc.code) from exc
        held = _settle(
            order, status=PaymentOrder.Status.NEEDS_REVIEW, failure_code=exc.code, **payment,
        )
        if held:
            logger.warning(
                "Paid ECPay order %s could not be credited: %s", order.merchant_trade_no, exc.code
            )
        return _reloaded(order, changed=held)
    return _reloaded(order, changed=True)


def _record_unpaid(order: PaymentOrder, fields: dict, code: str) -> PaymentOutcome:
    """結果不是付款成功：還在等的保持等待付款，明確失敗的記為付款未完成。"""
    if code in ecpay.NOT_YET_PAID_CODES:
        # 還沒付款、綠界那邊還沒有這張單、或付款結果待確認：保持等待付款
        return PaymentOutcome(order, "pending", changed=False)
    if order.status == PaymentOrder.Status.FAILED and order.rtn_code == code:
        return PaymentOutcome(order, order.status, changed=False)
    _settle(
        order,
        status=PaymentOrder.Status.FAILED,
        failure_code="payment_failed",
        **_payment_fields(fields),
    )
    return _reloaded(order, changed=True)


def _hold_amount_mismatch(order: PaymentOrder, fields: dict) -> PaymentOutcome:
    """付款成功但金額和訂單不符：不照單入帳，轉待人工處理。"""
    _settle(
        order,
        status=PaymentOrder.Status.NEEDS_REVIEW,
        failure_code="amount_mismatch",
        **_payment_fields(fields),
    )
    logger.warning(
        "ECPay order %s paid %r but expected %s",
        order.merchant_trade_no, fields.get("TradeAmt"), order.amount_twd,
    )
    return _reloaded(order, changed=True)


def _apply_to_open_order(
    order: PaymentOrder, fields: dict, *, config: ecpay.EcpayConfig, at,
) -> PaymentOutcome:
    """在寫入交易內依結果代碼入帳、記為付款未完成，或保持等待。"""
    code = str(fields.get("RtnCode", fields.get("TradeStatus", "")) or "").strip()
    if code != ecpay.RTN_CODE_PAID:
        return _record_unpaid(order, fields, code)

    if str(fields.get("SimulatePaid", "0")).strip() == "1":
        if not config.accept_simulated_payments:
            # 綠界後台的「模擬付款」：沒有真的收到錢，正式環境絕不入帳
            PaymentOrder.objects.filter(pk=order.pk).update(simulate_paid=True, updated_at=at)
            order.refresh_from_db()
            return PaymentOutcome(order, "simulated_ignored", changed=False)
        PaymentOrder.objects.filter(pk=order.pk).update(simulate_paid=True)
        order.simulate_paid = True

    if _as_int(fields.get("TradeAmt")) != order.amount_twd:
        return _hold_amount_mismatch(order, fields)
    return _grant(order, fields, at)


def apply_payment_result(
    order: PaymentOrder, fields: dict, *, config: ecpay.EcpayConfig, at=None,
) -> PaymentOutcome:
    """套用一份**已驗章**的付款結果（ReturnURL、OrderResultURL 或查詢結果）。

    fields 的 RtnCode（或查詢結果的 TradeStatus）決定方向：
    成功 → 入帳；失敗 → 記為付款未完成；還沒付 → 不動。
    已經定案的訂單再收到結果一律不動（冪等），重複通知回 changed=False。
    """
    at = current_time(at)
    if (
        fields.get("MerchantID") != order.merchant_id
        or fields.get("MerchantTradeNo") != order.merchant_trade_no
    ):
        raise ValueError("付款結果與訂單不一致。")

    try:
        with transaction.atomic():
            # SQLite 以 BEGIN IMMEDIATE 取得寫入權後才重讀，重送通知會看到前一筆的結果。
            order = PaymentOrder.objects.select_related("user").get(pk=order.pk)
            if not order.is_open:
                return PaymentOutcome(order, order.status, changed=False)
            return _apply_to_open_order(order, fields, config=config, at=at)
    except OperationalError as exc:
        # 等待寫入逾時或交易因鎖定衝突回滾，讓綠界稍後重送。
        if not is_lock_conflict(exc):
            raise
        raise PaymentRetryLater("database_locked") from exc


def record_payment_info(order: PaymentOrder, fields: dict) -> bool:
    """保存 ATM／超商代碼／條碼的取號結果，好在訂單頁提醒消費者去繳費。

    只收取號成功的；已經定案的訂單不再改。回傳有沒有寫入。
    """
    code = str(fields.get("RtnCode", "") or "").strip()
    if code not in (ecpay.RTN_CODE_ATM_NUMBER_ISSUED, ecpay.RTN_CODE_CVS_NUMBER_ISSUED):
        return False
    info = {
        key: str(fields.get(key, "") or "")[:40]
        for key in ("PaymentType", "BankCode", "vAccount", "PaymentNo", "Barcode1", "Barcode2", "Barcode3", "ExpireDate")
        if fields.get(key)
    }
    updated = PaymentOrder.objects.filter(
        pk=order.pk, status=PaymentOrder.Status.PENDING,
    ).update(
        payment_info=info,
        ecpay_trade_no=str(fields.get("TradeNo", "") or "")[:20],
        updated_at=timezone.now(),
    )
    return bool(updated)


def _throttle():
    """查詢節流用的跨行程快取。"""
    return caches["payments"]


def query_blocked(at=None) -> bool:
    """是不是還在綠界限流（403）後的 30 分鐘暫停期。"""
    blocked_until = _throttle().get(QUERY_BLOCKED_KEY)
    return bool(blocked_until and current_time(at).timestamp() < blocked_until)


def _claim_query_slot(at, *, order=None, force=False) -> bool:
    """佔下全站的查詢時段，指定訂單時在同一筆交易內複查狀態並記下查詢時間。

    檔案快取的 add 先查再寫，網站與排程可能同時拿到名額。SQLite 在進入
    atomic 時就執行 BEGIN IMMEDIATE，讓各行程依序佔位。
    送出網路查詢前先結束交易，避免等待綠界期間擋住其他寫入。
    """
    try:
        with transaction.atomic():
            if order is not None:
                # 等待寫入權時，另一條回呼可能已經將此訂單入帳，或已由別人查過。
                order.refresh_from_db(fields=["status", "last_queried_at"])
                if not query_allowed(order, at=at, force=force):
                    return False
            if not _throttle().add(QUERY_GLOBAL_KEY, at.timestamp(), QUERY_GLOBAL_INTERVAL_SECONDS):
                return False
            if order is not None:
                PaymentOrder.objects.filter(pk=order.pk).update(last_queried_at=at)
            return True
    except OperationalError as exc:
        if not is_lock_conflict(exc):
            raise
        return False


def query_allowed(order: PaymentOrder, *, at=None, force=False) -> bool:
    """這張單現在適不適合查：還開著、距上次查詢夠久、沒有在限流暫停期。

    全站間隔不在這裡看——它要在真正查詢前以 _claim_query_slot 原子佔位。
    """
    at = current_time(at)
    if not order.is_open:
        return False
    if not force and order.last_queried_at and at - order.last_queried_at < QUERY_MIN_INTERVAL:
        return False
    return not query_blocked(at)


def reconcile_order(order: PaymentOrder, *, config: ecpay.EcpayConfig, at=None, force=False) -> PaymentOutcome | None:
    """主動向綠界查詢一張還開著的單，查到付款成功就入帳。

    受節流保護：force 只略過「同一張單 30 秒」的間隔，全站間隔與限流暫停照樣遵守；
    沒有查就回 None。查詢失敗擲 ecpay.EcpayError，被綠界限流時整站暫停查詢 30 分鐘。
    """
    at = current_time(at)
    if not query_allowed(order, at=at, force=force):
        return None
    if order.merchant_id != config.merchant_id or order.environment != config.environment:
        # 換過特店或環境之後，舊單要用當時的特店才查得到；不拿錯的金鑰去問
        return None
    if not _claim_query_slot(at, order=order, force=force):
        return None
    order.last_queried_at = at
    try:
        fields = ecpay.query_trade_info(config, order.merchant_trade_no)
    except ecpay.EcpayError as exc:
        if exc.code == "rate_limited":
            _throttle().set(
                QUERY_BLOCKED_KEY, at.timestamp() + QUERY_BLOCKED_SECONDS, QUERY_BLOCKED_SECONDS
            )
        raise
    status = fields.get("TradeStatus", "")
    if status in ecpay.NOT_YET_PAID_CODES:
        return PaymentOutcome(order, "pending", changed=False)
    # 1 是已付款；其他代碼（10200095 交易未成立、10100058 付款失敗…）都記為付款未完成——
    # 付款未完成不是終點，之後真的付款成功仍會入帳。
    return apply_payment_result(order, {**fields, "RtnCode": status}, config=config, at=at)


def order_for_callback(fields: dict, config: ecpay.EcpayConfig):
    """驗章並找出綠界通知指的那張訂單。

    回傳 (order, error_code)：金流停用、驗章失敗、特店不符、找不到訂單都不碰資料。
    """
    if not ecpay.is_enabled() or not config.merchant_id or not config.hash_key or not config.hash_iv:
        return None, "ecpay_disabled"
    if not ecpay.verify_check_mac_value(fields, config.hash_key, config.hash_iv):
        return None, "check_mac_value_mismatch"
    if ecpay.ambiguous_fields(fields):
        # 簽章對得上、欄位卻被重新排列過（見 ecpay.ambiguous_fields）：綠界自己不會這樣送
        return None, "ambiguous_fields"
    if fields.get("MerchantID") != config.merchant_id:
        return None, "merchant_mismatch"
    order = (
        PaymentOrder.objects.select_related("user", "support_pack")
        .filter(merchant_trade_no=str(fields.get("MerchantTradeNo", ""))[:20])
        .first()
    )
    if order is None:
        return None, "order_not_found"
    if order.merchant_id != config.merchant_id:
        # 換過特店之後的舊單：簽章對得上也不套用，免得 apply_payment_result 的一致性檢查變成 500
        return None, "merchant_mismatch"
    return order, ""
