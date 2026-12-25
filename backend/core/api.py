"""JSON API 的共用工具：統一的請求解析與錯誤格式。

錯誤一律長這樣，前端只要看 HTTP 狀態碼與 error.code：

    {"error": {"code": "insufficient_credits", "message": "…", …}}
"""
import json
import re

from django.http import JsonResponse

# JSON 裡的空字元（NUL）只有這一種寫法；前面有奇數個反斜線時是「寫成文字的 u0000」，要保留。
_NUL_ESCAPE = re.compile(r"(?<!\\)((?:\\\\)*)\\u0000")


def json_body(request) -> dict:
    """讀取 JSON 請求本文；不是合法的 JSON 物件時當成空的。

    本文大小由 DATA_UPLOAD_MAX_MEMORY_SIZE 擋（超過回 400）；巢狀太深或整數超過
    Python 位數限制時一樣當成不合法，不讓解析器的錯誤變成 500。空字元直接去掉：
    PostgreSQL 的文字與 JSON 欄位都不接受它，留著會在寫入時變成 500。
    """
    try:
        text = request.body.decode("utf-8")
        data = json.loads(_NUL_ESCAPE.sub(r"\1", text) if r"\u0000" in text else text)
    except (ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def clean_text(params, key: str) -> str:
    """讀取網址參數或未經 Form 驗證的表單文字；空字元去掉的理由同 json_body。"""
    return params.get(key, "").replace("\x00", "")


def clean_id(raw) -> int | None:
    """接受整數及十進位字串當資料列 id；排除 bool、int() 不認得的字元與超出 BigAutoField 範圍的輸入。

    isdecimal 認得的數字（含全形）int() 都能解析；isdigit 會多放行「²」這類上標，int() 卻會炸。
    看不懂的一律回 None：呼叫端當成「找不到」，而不是把奇怪的值丟給資料庫變成 500。
    """
    if isinstance(raw, bool) or not isinstance(raw, (int, str)):
        return None
    if isinstance(raw, str):
        raw = raw.strip()
        if not raw.isdecimal() or len(raw) > 19:
            return None
    value = int(raw)
    return value if -(2**63) <= value < 2**63 else None


def api_error(code: str, message: str, status: int, **extra) -> JsonResponse:
    """統一的錯誤回應。extra 會併進 error 物件（例如餘額不足時的 balance）。"""
    return JsonResponse({"error": {"code": code, "message": message, **extra}}, status=status)
