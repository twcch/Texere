"""計費相關的業務規則：發放註冊 credits、購買贊助禮包。

規則集中在這一層，是因為它們有兩個共同的難處：

* **冪等** —— 註冊 credits 每個帳號只能發一次，不論從哪個入口建立帳號、
  也不論被呼叫幾次。
* **併發** —— 雙擊、重送與同時開兩個分頁都不能重複入帳。做法一律是
  「條件式 UPDATE（CAS）＋唯一約束」，由資料庫守門，不靠應用層先查再寫。

purchase_support_pack() 是唯一的入帳入口；view 只負責把錯誤翻成畫面訊息。
付費禮包一律先開綠界現金訂單，付款確認後由金流（payments app）帶著下單時的快照
（PurchaseTerms）呼叫它；不帶快照的直接領取只限免費禮包。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from django.contrib.auth import get_user_model
from django.db import IntegrityError, OperationalError, transaction
from django.db.models import F

from core.dates import current_time
from core.db_errors import is_lock_conflict
from core.models import SiteConfiguration
from core.texts import site_text

from .models import (
    CreditTransaction,
    SupportPack,
    SupportPackPurchase,
    SupportPackPurchaseState,
    next_eligible_after,
)


class SupportPackPurchaseError(Exception):
    """可安全顯示給購買頁的業務規則錯誤。"""

    def __init__(self, code: str, message: str, next_eligible_at=None):
        """code 給程式判斷、message 給人看；冷卻中時一併帶上解鎖時刻。"""
        self.code = code
        self.message = message
        self.next_eligible_at = next_eligible_at
        super().__init__(message)

    @classmethod
    def for_code(cls, code: str, next_eligible_at=None) -> SupportPackPurchaseError:
        """只知道狀態碼時，訊息取後台目前為這個碼設定的文案。"""
        return cls(code, purchase_error_message(code), next_eligible_at)


@dataclass(frozen=True)
class PurchaseTerms:
    """已付款訂單成立當下的交易條款：入帳以它為準，而不是禮包現在的樣子。

    下單到付款之間，後台可能改了禮包的 credits 或名稱（還沒有購買紀錄時允許改），
    也可能到了結束販售時間——消費者付的是下單那一刻看到的條件，入帳就照那個條件。
    """

    name: str
    credits: int
    price_twd: int
    action: str


PURCHASE_ERROR_TEXT_KEYS = {
    "authentication_required": "plans.error_authentication_required",
    "inactive": "plans.error_inactive",
    "not_started": "plans.error_not_started",
    "ended": "plans.error_ended",
    "already_purchased": "plans.error_already_purchased",
    "purchase_cooldown": "plans.error_purchase_cooldown",
    "purchase_conflict": "plans.error_purchase_conflict",
    "not_found": "plans.error_not_found",
    "payment_required": "plans.error_payment_required",
    "request_key_conflict": "plans.error_request_key_conflict",
}


def purchase_error_message(code: str) -> str:
    """每次購買時讀取後台文案，狀態碼不受文字修改影響；沒有專屬文案的碼給一句通用說法。"""
    return site_text(PURCHASE_ERROR_TEXT_KEYS.get(code, "plans.error_unavailable"))


def purchase_error(status: dict) -> SupportPackPurchaseError:
    """把 SupportPack.purchase_status() 回報的不可購買狀態翻成帶訊息的例外。"""
    return SupportPackPurchaseError.for_code(status["code"], status.get("next_eligible_at"))


def require_member(user) -> None:
    """只有已登入、已存檔的會員能開單或領取；其餘一律請對方先登入。"""
    if (
        user is None
        or not getattr(user, "is_authenticated", False)
        or not getattr(user, "pk", None)
    ):
        raise SupportPackPurchaseError.for_code("authentication_required")


def support_pack_id(support_pack) -> int:
    """呼叫端可以給禮包物件，也可以給表單送來的主鍵；看不懂的一律當成找不到。"""
    try:
        return int(getattr(support_pack, "pk", support_pack))
    except (TypeError, ValueError) as exc:
        raise SupportPackPurchaseError.for_code("not_found") from exc


def grant_registration_credits(user, amount=None, action=None, at=None) -> int:
    """為帳號發放一次性基礎 credits；重複呼叫永遠不會再次入帳。"""
    if user is None or not getattr(user, "pk", None):
        raise ValueError("必須先建立會員，才能發放基礎 credits。")

    at = current_time(at)
    if amount is None:
        amount = SiteConfiguration.get().registration_credits
    amount = int(amount)
    if amount < 0:
        raise ValueError("基礎 credits 不可為負數。")
    UserModel = get_user_model()

    with transaction.atomic():
        locked_user = UserModel.objects.select_for_update().get(pk=user.pk)
        if locked_user.registration_credits_granted_at is not None:
            _copy_grant_state(locked_user, to=user)
            return 0

        granted = UserModel.objects.filter(
            pk=locked_user.pk,
            registration_credits_granted_at__isnull=True,
        ).update(
            credits=F("credits") + amount,
            registration_credits_granted_at=at,
            registration_credits_granted_amount=amount,
        )
        if not granted:
            _copy_grant_state(UserModel.objects.get(pk=locked_user.pk), to=user)
            return 0

        if amount:
            CreditTransaction.objects.create(
                user=locked_user,
                action=action or site_text("tx.registration_default"),
                model_name="—",
                delta=amount,
            )

    user.registration_credits_granted_at = at
    user.registration_credits_granted_amount = amount
    user.credits = locked_user.credits + amount
    return amount


def _copy_grant_state(stored, *, to) -> None:
    """已經發過的帳號不再入帳，但呼叫端手上的物件要跟上資料庫裡的發放紀錄與餘額。"""
    to.registration_credits_granted_at = stored.registration_credits_granted_at
    to.registration_credits_granted_amount = stored.registration_credits_granted_amount
    to.credits = stored.credits


@dataclass(frozen=True)
class _PurchaseClaim:
    """搶到的那一次購買：第幾次買、什麼時候買的、下次什麼時候才能再買。"""

    sequence: int
    at: datetime
    next_eligible_at: datetime | None


def _parse_request_key(request_key) -> UUID | None:
    """購買請求識別碼必須是 UUID；給了卻看不懂的不當成沒給，直接拒絕。"""
    if request_key is None:
        return None
    try:
        return UUID(str(request_key))
    except (ValueError, TypeError, AttributeError) as exc:
        raise SupportPackPurchaseError.for_code("request_key_conflict") from exc


def _locked_purchase_state(user, support_pack) -> SupportPackPurchaseState:
    """取得（必要時建立）這個人對這個禮包的購買狀態，並鎖住那一列。

    先 get_or_create 再 select_for_update：兩個併發請求同時進來時，
    第一步靠唯一約束收斂成同一列，第二步再序列化對那一列的存取。
    """
    # get_or_create 內建唯一鍵衝突重查；接著鎖定同一列，供支援列鎖的資料庫使用。
    SupportPackPurchaseState.objects.get_or_create(
        user=user,
        support_pack=support_pack,
    )
    return SupportPackPurchaseState.objects.select_for_update().get(
        user=user,
        support_pack=support_pack,
    )


def _claim_purchase_state(state, support_pack, at) -> _PurchaseClaim | None:
    """以 CAS 佔下這一次購買：條件是「狀態仍停在我讀到的樣子」；沒搶到回 None。

    呼叫端已經鎖住狀態列；條件式 UPDATE 是第二道守門，就算日後有路徑漏了鎖，
    搶輸的人也只會更新到 0 列，呼叫端據此回報「重複送出」而不是重複入帳。
    """
    claim = _PurchaseClaim(
        sequence=state.purchase_count + 1,
        at=at,
        next_eligible_at=next_eligible_after(at, support_pack.purchase_interval_days),
    )
    unchanged = SupportPackPurchaseState.objects.filter(
        pk=state.pk,
        purchase_count=state.purchase_count,
    )
    if state.next_eligible_at is None:
        unchanged = unchanged.filter(next_eligible_at__isnull=True)
    else:
        unchanged = unchanged.filter(next_eligible_at=state.next_eligible_at)
    claimed = unchanged.update(
        purchase_count=claim.sequence,
        last_purchased_at=at,
        next_eligible_at=claim.next_eligible_at,
        updated_at=at,
    )
    return claim if claimed else None


def _lost_claim_error(state, support_pack, at) -> SupportPackPurchaseError:
    """CAS 沒搶到時，依搶贏的那一方寫下的狀態說明原因：已買過、冷卻中，或單純撞在一起。"""
    latest = SupportPackPurchaseState.objects.get(pk=state.pk)
    if support_pack.purchase_interval_days == 0 and latest.purchase_count:
        return SupportPackPurchaseError.for_code("already_purchased")
    if latest.next_eligible_at and at < latest.next_eligible_at:
        return SupportPackPurchaseError.for_code("purchase_cooldown", latest.next_eligible_at)
    return SupportPackPurchaseError.for_code("purchase_conflict", latest.next_eligible_at)


def _replayed_purchase(user, pack_id, request_key):
    """重送同一請求回傳原購買；同一識別碼不可改買另一個禮包。"""
    if request_key is None:
        return None
    purchase = SupportPackPurchase.objects.filter(user=user, request_key=request_key).first()
    if purchase is None:
        return None
    if purchase.support_pack_id != pack_id:
        raise SupportPackPurchaseError.for_code("request_key_conflict")
    user.refresh_from_db(fields=["credits"])
    return purchase


def _free_claim_terms(support_pack) -> PurchaseTerms:
    """沒有付款快照的直接領取：只限免費禮包，條款就是禮包當下的設定。"""
    if support_pack.price_twd:
        raise SupportPackPurchaseError.for_code("payment_required")
    return PurchaseTerms(
        name=support_pack.name,
        credits=support_pack.credits,
        price_twd=0,
        action=site_text("tx.plan_change", plan=support_pack.name),
    )


def _record_purchase(locked_user, support_pack, claim, terms, request_key) -> SupportPackPurchase:
    """入帳：餘額、點數流水與購買紀錄一起寫，購買紀錄留下當時條款的快照。"""
    balance_after = locked_user.credits + terms.credits
    get_user_model().objects.filter(pk=locked_user.pk).update(
        credits=F("credits") + terms.credits
    )
    credit_transaction = CreditTransaction.objects.create(
        user=locked_user,
        action=terms.action,
        model_name="—",
        delta=terms.credits,
    )
    period_key = (
        "lifetime"
        if support_pack.purchase_interval_days == 0
        else f"rolling:{claim.sequence}"
    )
    return SupportPackPurchase.objects.create(
        user=locked_user,
        support_pack=support_pack,
        purchase_sequence=claim.sequence,
        period_key=period_key,
        period_started_at=claim.at,
        period_ends_at=claim.next_eligible_at,
        purchased_at=claim.at,
        support_pack_name=terms.name,
        credits_granted=terms.credits,
        price_twd_snapshot=terms.price_twd,
        request_key=request_key,
        balance_after=balance_after,
        transaction=credit_transaction,
    )


def _complete_purchase(locked_user, pack_id, *, at, terms, request_key) -> SupportPackPurchase:
    """在已鎖住會員列的交易裡完成一次新的購買：確認資格、佔下這一次、入帳。"""
    try:
        support_pack = SupportPack.objects.select_for_update().get(pk=pack_id)
    except SupportPack.DoesNotExist as exc:
        raise SupportPackPurchaseError.for_code("not_found") from exc

    state = _locked_purchase_state(locked_user, support_pack)
    status = support_pack.purchase_status(locked_user, at, check_sale_window=terms is None)
    if not status["can_purchase"]:
        raise purchase_error(status)
    claim = _claim_purchase_state(state, support_pack, at)
    if claim is None:
        raise _lost_claim_error(state, support_pack, at)
    if terms is None:
        terms = _free_claim_terms(support_pack)
    return _record_purchase(locked_user, support_pack, claim, terms, request_key)


def _constraint_conflict_error(user, pack_id, at, *, check_sale_window) -> SupportPackPurchaseError:
    """唯一約束擋下這一筆之後，照現在的購買資格說明原因；看不出原因就是撞在一起。"""
    current_pack = SupportPack.objects.filter(pk=pack_id).first()
    if current_pack is not None:
        status = current_pack.purchase_status(user, at, check_sale_window=check_sale_window)
        if not status["can_purchase"]:
            return purchase_error(status)
    return SupportPackPurchaseError.for_code("purchase_conflict")


def purchase_support_pack(
    *, user, support_pack, at=None, terms=None, request_key=None,
) -> SupportPackPurchase:
    """發 credits、購買紀錄與購買狀態在同一交易完成；重送 request_key 不重複入帳。

    terms 是已付款現金訂單下單當下的快照：依快照結算並略過販售窗（付的是下單那一刻的條件）。
    不帶 terms 只能直接領取免費禮包；付費禮包必須先開現金訂單，付款確認後才會走到這裡。
    """
    require_member(user)
    pack_id = support_pack_id(support_pack)
    request_key = _parse_request_key(request_key)
    at = current_time(at)

    try:
        with transaction.atomic():
            locked_user = get_user_model().objects.select_for_update().get(pk=user.pk)
            replay = _replayed_purchase(user, pack_id, request_key)
            if replay is not None:
                return replay
            purchase = _complete_purchase(
                locked_user, pack_id, at=at, terms=terms, request_key=request_key,
            )
    except IntegrityError as exc:
        # 唯一約束是 CAS 之外的最後防線；整個 atomic 已回滾，不會留下第二次點數或流水。
        replay = _replayed_purchase(user, pack_id, request_key)
        if replay is not None:
            return replay
        raise _constraint_conflict_error(
            user, pack_id, at, check_sale_window=terms is None,
        ) from exc
    except OperationalError as exc:
        # 兩筆購買同時寫入而死結時，PostgreSQL 會中止其中一筆。
        # atomic 已完整回滾，轉成可重試的業務錯誤，絕不留下半筆點數或 500。
        if not is_lock_conflict(exc):
            raise
        raise SupportPackPurchaseError.for_code("purchase_conflict") from exc

    user.credits = purchase.balance_after
    return purchase
