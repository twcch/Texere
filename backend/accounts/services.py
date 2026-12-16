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
from uuid import UUID

from django.contrib.auth import get_user_model
from django.db import IntegrityError, OperationalError, transaction
from django.db.models import F

from core.dates import current_time as _current_time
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
    """每次購買時讀取後台文案，狀態碼不受文字修改影響。"""
    return site_text(PURCHASE_ERROR_TEXT_KEYS.get(code, "plans.error_unavailable"))


def purchase_error(status: dict) -> SupportPackPurchaseError:
    """把不可購買的狀態碼翻成帶訊息的例外；未知的碼給一句通用說法。"""
    code = status["code"]
    return SupportPackPurchaseError(
        code,
        purchase_error_message(code),
        status.get("next_eligible_at"),
    )


def grant_registration_credits(user, amount=None, action=None, at=None) -> int:
    """為帳號發放一次性基礎 credits；重複呼叫永遠不會再次入帳。"""
    if user is None or not getattr(user, "pk", None):
        raise ValueError("必須先建立會員，才能發放基礎 credits。")

    at = _current_time(at)
    if amount is None:
        amount = SiteConfiguration.get().registration_credits
    amount = int(amount)
    if amount < 0:
        raise ValueError("基礎 credits 不可為負數。")
    UserModel = get_user_model()

    with transaction.atomic():
        locked_user = UserModel.objects.select_for_update().get(pk=user.pk)
        if locked_user.registration_credits_granted_at is not None:
            user.registration_credits_granted_at = locked_user.registration_credits_granted_at
            user.registration_credits_granted_amount = locked_user.registration_credits_granted_amount
            user.credits = locked_user.credits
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
            current = UserModel.objects.get(pk=locked_user.pk)
            user.registration_credits_granted_at = current.registration_credits_granted_at
            user.registration_credits_granted_amount = current.registration_credits_granted_amount
            user.credits = current.credits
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


def _claim_purchase_state(state, support_pack, at):
    """以 CAS 佔下這一次購買：條件是「狀態仍停在我讀到的樣子」。

    呼叫端已經鎖住狀態列；條件式 UPDATE 是第二道守門，就算日後有路徑漏了鎖，
    搶輸的人也只會更新到 0 列，呼叫端據此回報「重複送出」而不是重複入帳。
    """
    old_count = state.purchase_count
    sequence = old_count + 1
    next_eligible_at = next_eligible_after(at, support_pack.purchase_interval_days)
    claim = SupportPackPurchaseState.objects.filter(
        pk=state.pk,
        purchase_count=old_count,
    )
    if state.next_eligible_at is None:
        claim = claim.filter(next_eligible_at__isnull=True)
    else:
        claim = claim.filter(next_eligible_at=state.next_eligible_at)
    claimed = claim.update(
        purchase_count=sequence,
        last_purchased_at=at,
        next_eligible_at=next_eligible_at,
        updated_at=at,
    )
    return bool(claimed), sequence, next_eligible_at


def _replayed_purchase(user, pack_id, request_key):
    """重送同一請求回傳原購買；同一識別碼不可改買另一個禮包。"""
    if request_key is None:
        return None
    purchase = SupportPackPurchase.objects.filter(user=user, request_key=request_key).first()
    if purchase is None:
        return None
    if purchase.support_pack_id != pack_id:
        raise purchase_error({"code": "request_key_conflict"})
    user.refresh_from_db(fields=["credits"])
    return purchase


def purchase_support_pack(*, user, support_pack, at=None, terms=None, request_key=None) -> SupportPackPurchase:
    """發 credits、購買紀錄與購買狀態在同一交易完成；重送 request_key 不重複入帳。

    terms 是已付款現金訂單下單當下的快照：依快照結算並略過販售窗（付的是下單那一刻的條件）。
    不帶 terms 只能直接領取免費禮包；付費禮包必須先開現金訂單，付款確認後才會走到這裡。
    """
    if user is None or not getattr(user, "is_authenticated", False) or not getattr(user, "pk", None):
        raise SupportPackPurchaseError(
            "authentication_required",
            purchase_error_message("authentication_required"),
        )
    try:
        pack_id = int(getattr(support_pack, "pk", support_pack))
    except (ValueError, TypeError) as exc:
        raise purchase_error({"code": "not_found"}) from exc
    if request_key is not None:
        try:
            request_key = UUID(str(request_key))
        except (ValueError, TypeError, AttributeError) as exc:
            raise purchase_error({"code": "request_key_conflict"}) from exc
    at = _current_time(at)
    check_sale_window = terms is None
    UserModel = get_user_model()

    try:
        with transaction.atomic():
            locked_user = UserModel.objects.select_for_update().get(pk=user.pk)
            replay = _replayed_purchase(user, pack_id, request_key)
            if replay is not None:
                return replay
            try:
                locked_pack = SupportPack.objects.select_for_update().get(pk=pack_id)
            except SupportPack.DoesNotExist as exc:
                raise SupportPackPurchaseError(
                    "not_found", purchase_error_message("not_found")
                ) from exc

            state = _locked_purchase_state(locked_user, locked_pack)
            status = locked_pack.purchase_status(
                locked_user, at, check_sale_window=check_sale_window
            )
            if not status["can_purchase"]:
                raise purchase_error(status)

            claimed, sequence, next_eligible_at = _claim_purchase_state(
                state, locked_pack, at
            )
            if not claimed:
                latest = SupportPackPurchaseState.objects.get(pk=state.pk)
                if locked_pack.purchase_interval_days == 0 and latest.purchase_count:
                    status = {
                        "code": "already_purchased",
                        "next_eligible_at": None,
                    }
                elif latest.next_eligible_at and at < latest.next_eligible_at:
                    status = {
                        "code": "purchase_cooldown",
                        "next_eligible_at": latest.next_eligible_at,
                    }
                else:
                    status = {
                        "code": "purchase_conflict",
                        "next_eligible_at": latest.next_eligible_at,
                    }
                raise purchase_error(status)

            if terms is None:
                if locked_pack.price_twd:
                    raise purchase_error({"code": "payment_required"})
                terms = PurchaseTerms(
                    name=locked_pack.name,
                    credits=locked_pack.credits,
                    price_twd=0,
                    action=site_text("tx.plan_change", plan=locked_pack.name),
                )
            balance_after = locked_user.credits + terms.credits
            UserModel.objects.filter(pk=locked_user.pk).update(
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
                if locked_pack.purchase_interval_days == 0
                else f"rolling:{sequence}"
            )
            purchase = SupportPackPurchase.objects.create(
                user=locked_user,
                support_pack=locked_pack,
                purchase_sequence=sequence,
                period_key=period_key,
                period_started_at=at,
                period_ends_at=next_eligible_at,
                purchased_at=at,
                support_pack_name=terms.name,
                credits_granted=terms.credits,
                price_twd_snapshot=terms.price_twd,
                request_key=request_key,
                balance_after=balance_after,
                transaction=credit_transaction,
            )
    except IntegrityError as exc:
        # 唯一約束是 CAS 之外的最後防線；整個 atomic 已回滾，不會留下第二次點數或流水。
        replay = _replayed_purchase(user, pack_id, request_key)
        if replay is not None:
            return replay
        current_pack = SupportPack.objects.filter(pk=pack_id).first()
        if current_pack is not None:
            status = current_pack.purchase_status(
                user, at, check_sale_window=check_sale_window
            )
            if not status["can_purchase"]:
                raise purchase_error(status) from exc
        raise SupportPackPurchaseError(
            "purchase_conflict",
            purchase_error_message("purchase_conflict"),
        ) from exc
    except OperationalError as exc:
        # 兩筆購買同時寫入而死結時，PostgreSQL 會中止其中一筆。
        # atomic 已完整回滾，轉成可重試的業務錯誤，絕不留下半筆點數或 500。
        if not is_lock_conflict(exc):
            raise
        raise SupportPackPurchaseError(
            "purchase_conflict",
            purchase_error_message("purchase_conflict"),
        ) from exc

    user.credits = balance_after
    return purchase
