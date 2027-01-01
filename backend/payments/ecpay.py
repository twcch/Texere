"""綠界 ECPay 全方位金流（AIO V5）的協定層：簽章、組參數、查詢訂單。

這裡刻意不碰資料庫——只處理「跟綠界講話」這件事，訂單狀態怎麼變由 payments.services 決定。
規格出處是 https://developers.ecpay.com.tw （2862 產生訂單、2878 付款結果通知、
2890 查詢訂單、2902 檢查碼），實作已對過官方範例與 stage 環境。

幾個容易踩的坑，都是實測踩過才寫進來的：

* **CheckMacValue 的編碼要跟 .NET 的 HttpUtility.UrlEncode 一模一樣**：空白變 `+`、
  `-_.!*()` 不編碼、其餘全部 `%XX`（含 `~` → `%7e`）。官方 Python SDK 漏了 `~`，
  商品名稱裡有 `~` 就會被綠界退回 10200073。
* **QueryTradeInfo 的回應不是 URL 編碼**：中文、空白、`/` 原樣出現。用 parse_qsl 會把
  `+` 變成空白、把 `%xx` 解碼，驗章就對不起來，所以手動切。
* 查詢太頻繁綠界會回 HTTP 403 並封鎖 30 分鐘；呼叫端要自己節流。
"""
from __future__ import annotations

import hashlib
import hmac
import re
import time
from dataclasses import dataclass, field
from urllib.parse import quote_plus

import requests
from django.conf import settings
from django.views.decorators.debug import sensitive_variables

ENDPOINTS = {
    "stage": {
        "checkout": "https://payment-stage.ecpay.com.tw/Cashier/AioCheckOut/V5",
        "query": "https://payment-stage.ecpay.com.tw/Cashier/QueryTradeInfo/V5",
    },
    "production": {
        "checkout": "https://payment.ecpay.com.tw/Cashier/AioCheckOut/V5",
        "query": "https://payment.ecpay.com.tw/Cashier/QueryTradeInfo/V5",
    },
}

# 付款結果通知與查詢共用的狀態碼
RTN_CODE_PAID = "1"
TRADE_STATUS_UNPAID = "0"
# 這些代碼都代表「還沒有結果」，不是失敗：還沒付、綠界那邊還沒有這張單、付款結果待確認。
# 其餘非 1 的代碼（訂單未成立 10200095、刷卡被拒、3D 驗證失敗 10100058…）才算付款未完成。
NOT_YET_PAID_CODES = {"", TRADE_STATUS_UNPAID, "10200047", "10300066"}
# 查詢本身被綠界拒絕（不是訂單的狀態）：TimeStamp 過期（多半是伺服器時鐘不準）、檢查碼錯誤。
# 這些要當成查詢失敗往外報，絕不能拿來改訂單狀態。
QUERY_REJECTED_CODES = {
    "10200084": "綠界拒絕查詢：TimeStamp 已過期，請確認伺服器時鐘是否準確。",
    "10200073": "綠界拒絕查詢：檢查碼錯誤，請確認 HashKey／HashIV。",
}
_CHECK_MAC_VALUE_FORMAT = re.compile(r"^[0-9A-Fa-f]{64}$")
# 取號成功（ATM 是 2，超商代碼與條碼是 10100073）
RTN_CODE_ATM_NUMBER_ISSUED = "2"
RTN_CODE_CVS_NUMBER_ISSUED = "10100073"

# 這些付款方式要等消費者之後去繳費，才有「取號結果」這一步
OFFLINE_PAYMENTS = {"ALL", "ATM", "CVS", "BARCODE"}

QUERY_TIMEOUT = 10
# 綠界要求 ItemName／TradeDesc 不要帶特殊字元：& 會切壞 QueryTradeInfo 的回應、
# # 是多品項的分隔符號、+ % 在編碼時容易出事、<> 會被當成 HTML 擋下
_UNSAFE_TEXT = re.compile(r"[#&+%<>\"'\\\r\n\t]")
_SAFE_URL_CHARACTERS = "-_.!*()"


class EcpayError(Exception):
    """跟綠界溝通失敗：網路錯誤、HTTP 錯誤、回應驗章失敗或格式看不懂。"""

    def __init__(self, code: str, message: str):
        """code 給程式判斷與稽核，message 給營運人員看。"""
        self.code = code
        self.message = message
        super().__init__(message)


@dataclass(frozen=True)
class EcpayConfig:
    """一次呼叫要用的那組特店設定。從 settings 讀，測試可以直接建一個。"""

    environment: str
    merchant_id: str
    # repr=False：設定物件出現在錯誤頁或 log 的區域變數裡時，不會把金鑰一起印出來
    hash_key: str = field(repr=False)
    hash_iv: str = field(repr=False)
    choose_payment: str = "Credit"
    accept_simulated_payments: bool = False

    @classmethod
    def from_settings(cls) -> "EcpayConfig":
        """讀取環境變數整理好的設定（見 config/settings.py）。"""
        return cls(
            environment=settings.ECPAY_ENVIRONMENT,
            merchant_id=settings.ECPAY_MERCHANT_ID,
            hash_key=settings.ECPAY_HASH_KEY,
            hash_iv=settings.ECPAY_HASH_IV,
            choose_payment=settings.ECPAY_CHOOSE_PAYMENT,
            accept_simulated_payments=settings.ECPAY_ACCEPT_SIMULATED_PAYMENTS,
        )

    @property
    def checkout_url(self) -> str:
        """消費者要被送去的付款頁。"""
        return ENDPOINTS[self.environment]["checkout"]

    @property
    def query_url(self) -> str:
        """伺服器對伺服器的訂單查詢。"""
        return ENDPOINTS[self.environment]["query"]

    @property
    def is_stage(self) -> bool:
        """測試環境：不會真的扣款，畫面上要講清楚。"""
        return self.environment == "stage"

    @property
    def uses_offline_payment(self) -> bool:
        """付款方式裡有沒有「先取號、之後才繳費」的選項。"""
        return self.choose_payment in OFFLINE_PAYMENTS


def is_enabled() -> bool:
    """這個站現在是不是用綠界收款。"""
    return bool(getattr(settings, "ECPAY_ENABLED", False))


def _dotnet_url_encode(value: str) -> str:
    """模仿 .NET HttpUtility.UrlEncode：空白 → +、-_.!*() 保留、~ 也要編碼。

    Python 3.7 起 quote 一律不編碼 `~`，而綠界那端會編成 `%7e`，
    不補這一步，含 `~` 的參數就會簽出不一樣的檢查碼。
    """
    return quote_plus(value, safe=_SAFE_URL_CHARACTERS, encoding="utf-8").replace("~", "%7E")


@sensitive_variables("hash_key", "hash_iv", "raw", "encoded")
def check_mac_value(params, hash_key: str, hash_iv: str) -> str:
    """計算 CheckMacValue（SHA256，EncryptType=1）。

    除了 CheckMacValue 本身，收到的每一個欄位都要算進去——空值、小寫開頭的欄位都一樣；
    排序以不分大小寫的鍵名為準（等同官方 PHP SDK 的 strcasecmp）。
    """
    items = [
        (str(key), "" if value is None else str(value))
        for key, value in params.items()
        if key != "CheckMacValue"
    ]
    items.sort(key=lambda item: item[0].lower())
    raw = (
        f"HashKey={hash_key}"
        + "".join(f"&{key}={value}" for key, value in items)
        + f"&HashIV={hash_iv}"
    )
    encoded = _dotnet_url_encode(raw).lower()
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest().upper()


@sensitive_variables("hash_key", "hash_iv")
def verify_check_mac_value(params, hash_key: str, hash_iv: str) -> bool:
    """驗證綠界送來的資料沒被竄改。比較用 constant-time，不給時序攻擊留縫。

    格式不對（不是 64 個十六進位字元）的直接判失敗：compare_digest 遇到非 ASCII 的字串
    會擲 TypeError，任何人亂填一個字就能讓回呼 500。
    """
    received = str(params.get("CheckMacValue", "") or "")
    if not hash_key or not hash_iv:
        # 沒有金鑰（金流停用）就沒有任何簽章可信：空金鑰算出來的簽章誰都做得出來
        return False
    if not _CHECK_MAC_VALUE_FORMAT.match(received):
        return False
    expected = check_mac_value(params, hash_key, hash_iv)
    return hmac.compare_digest(expected.encode("ascii"), received.upper().encode("ascii"))


def safe_text(value: str, limit: int) -> str:
    """把要送給綠界的中文說明整理乾淨：去掉特殊字元、合併空白、限制長度。

    ItemName 超過上限會被綠界從中間截斷，截在多位元組字元上會讓檢查碼對不起來而掉單，
    所以寧可自己先截短。
    """
    cleaned = _UNSAFE_TEXT.sub(" ", str(value or ""))
    cleaned = " ".join(cleaned.split())
    return cleaned[:limit].strip()


def format_trade_date(moment) -> str:
    """MerchantTradeDate 的格式：當地時間 yyyy/MM/dd HH:mm:ss（用錯分隔符號會被退回）。"""
    from django.utils import timezone

    return timezone.localtime(moment).strftime("%Y/%m/%d %H:%M:%S")


def checkout_params(
    config: EcpayConfig,
    *,
    merchant_trade_no: str,
    trade_date,
    amount: int,
    item_name: str,
    trade_desc: str,
    return_url: str,
    order_result_url: str,
    client_back_url: str = "",
    payment_info_url: str = "",
) -> dict:
    """組出 AioCheckOut V5 要 POST 的全部欄位（含 CheckMacValue）。

    不送的欄位就不要放：綠界看到不認得的參數會直接回 10100050。
    PaymentInfoURL 只對 ATM／超商代碼／條碼有意義，純信用卡時不送。
    ClientBackURL 是綠界頁面上的「返回商店」按鈕：即時付款有 OrderResultURL 會優先導回，
    但 ATM／超商取號完成頁、簡訊驗證失敗頁只認它，不給的話消費者會被困在綠界。
    """
    params = {
        "MerchantID": config.merchant_id,
        "MerchantTradeNo": merchant_trade_no,
        "MerchantTradeDate": format_trade_date(trade_date),
        "PaymentType": "aio",
        "TotalAmount": str(int(amount)),
        "TradeDesc": safe_text(trade_desc, 200),
        "ItemName": safe_text(item_name, 200),
        "ReturnURL": return_url,
        "OrderResultURL": order_result_url,
        "ChoosePayment": config.choose_payment,
        "EncryptType": "1",
    }
    if client_back_url:
        params["ClientBackURL"] = client_back_url
    if payment_info_url and config.uses_offline_payment:
        params["PaymentInfoURL"] = payment_info_url
    params["CheckMacValue"] = check_mac_value(params, config.hash_key, config.hash_iv)
    return params


def parse_raw_response(body: str) -> dict:
    """解析 QueryTradeInfo 那種「沒編碼的 querystring」。

    不能用 parse_qsl：它會把 `+` 當空白、把 `%xx` 解碼，跟綠界簽章時用的原文就對不上了。
    """
    result = {}
    for part in body.strip().split("&"):
        if not part:
            continue
        key, _, value = part.partition("=")
        result[key] = value
    return result


@sensitive_variables("params")
def query_trade_info(config: EcpayConfig, merchant_trade_no: str, *, now=None) -> dict:
    """向綠界查詢一筆訂單的付款狀態（伺服器對伺服器，權威來源）。

    回傳驗章過的欄位；TradeStatus 1 是已付款、0 是還沒付、10200095 是交易沒成立。
    TimeStamp 只在 3 分鐘內有效，所以一定要用當下時間。任何一種失敗都擲 EcpayError。
    """
    params = {
        "MerchantID": config.merchant_id,
        "MerchantTradeNo": merchant_trade_no,
        "TimeStamp": str(int(now if now is not None else time.time())),
    }
    params["CheckMacValue"] = check_mac_value(params, config.hash_key, config.hash_iv)
    try:
        response = requests.post(config.query_url, data=params, timeout=QUERY_TIMEOUT, allow_redirects=False)
    except requests.RequestException as exc:
        raise EcpayError("network_error", f"無法連線到綠界：{exc.__class__.__name__}") from exc
    if response.status_code == 403:
        raise EcpayError("rate_limited", "綠界暫時拒絕查詢（查詢過於頻繁，約 30 分鐘後解除）。")
    if response.status_code != 200:
        raise EcpayError("http_error", f"綠界查詢回應 HTTP {response.status_code}。")
    response.encoding = "utf-8"
    data = parse_raw_response(response.text)
    if "TradeStatus" not in data:
        raise EcpayError("bad_response", "看不懂綠界的查詢回應。")
    if not verify_check_mac_value(data, config.hash_key, config.hash_iv):
        raise EcpayError("check_mac_value_mismatch", "綠界查詢回應的檢查碼不符。")
    if data.get("MerchantTradeNo") != merchant_trade_no or data.get("MerchantID") != config.merchant_id:
        raise EcpayError("order_mismatch", "綠界回應的訂單與查詢的訂單不一致。")
    rejected = QUERY_REJECTED_CODES.get(data.get("TradeStatus", ""))
    if rejected:
        raise EcpayError("query_rejected", rejected)
    return data


# 會影響入帳判斷的欄位。CheckMacValue 會把鍵名轉小寫、又把 `&k=v` 串在一起才簽，
# 所以「把鍵名改成別的大小寫」或「把 `&SimulatePaid=1` 摺進前一個欄位的值」都不會改變簽章——
# 驗章之外還要擋掉這兩種寫法，否則讀不到 SimulatePaid 就會被當成真的付款。
CANONICAL_FIELDS = (
    "MerchantID", "MerchantTradeNo", "RtnCode", "RtnMsg", "TradeAmt", "TradeNo",
    "SimulatePaid", "PaymentDate", "PaymentType", "TradeStatus",
)
_CANONICAL_BY_LOWER = {name.lower(): name for name in CANONICAL_FIELDS}


def ambiguous_fields(fields) -> bool:
    """欄位有沒有可能是被重新排列過的簽章資料：大小寫不同的重複鍵、非正式大小寫的關鍵欄位、值裡含 `&`。"""
    seen = set()
    for key, value in fields.items():
        lowered = key.lower()
        if lowered in seen:
            return True
        seen.add(lowered)
        canonical = _CANONICAL_BY_LOWER.get(lowered)
        if canonical is not None and key != canonical:
            return True
        if key != "CheckMacValue" and "&" in str(value):
            return True
    return False
