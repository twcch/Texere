"""OpenRouter Adapter：集中 HTTP、串流、重試與稽核事件的生命週期。"""
import json
from collections.abc import Callable, Iterator
from contextlib import closing, nullcontext

import requests

from .contracts import CallRecord, LlmConfiguration, LlmError

REQUEST_TIMEOUT = (10, 300)  # 連線、讀取秒數；長章節生成保留足夠讀取時間。


def _headers(config: LlmConfiguration) -> dict:
    """送給 OpenRouter 的標頭。沒有金鑰就當場擋下，不必等對方回 401。"""
    if not config.openrouter_api_key or not config.openrouter_api_key.strip():
        raise LlmError(
            "尚未設定 OpenRouter API Key，請至後台「全站設定」填入。",
            text_key="errors.no_api_key",
        )
    # HTTP header 只能是 ASCII；後台若填了非英文名稱則退回預設值
    title = (config.site_name_latin or "").strip()
    if not title.isascii() or not title:
        title = "Texere"
    return {
        "Authorization": f"Bearer {config.openrouter_api_key.strip()}",
        "Content-Type": "application/json",
        # OpenRouter 建議的來源標記（顯示於其後台統計）
        "HTTP-Referer": "http://localhost:8000",
        "X-Title": title,
    }


def _endpoint(config: LlmConfiguration) -> str:
    """完整的 chat completions 網址。後台填的位址結尾有沒有斜線都能接。

    主機不在白名單就在這裡擋下：金鑰只會被送到允許的主機，資料庫裡存著壞位址也一樣。
    """
    # 這個模組刻意不在匯入時載入 Django（parsers／transport 可獨立測試），白名單檢查用到才匯入
    from core.hosts import openrouter_url_problem

    base_url = config.openrouter_base_url
    problem = openrouter_url_problem(base_url)
    if problem:
        raise LlmError(
            f"OpenRouter API 位址不在允許的主機清單：{problem}",
            text_key="errors.llm_base_url_blocked",
        )
    return base_url.rstrip("/") + "/chat/completions"


# 常見狀態碼各有對應說法：「金鑰過期」要找站長、「額度不足」要去儲值、「流量限制」等一下再試，
# 處理方式完全不同，混成一句「生成失敗」等於什麼都沒說。
_STATUS_ERRORS = {
    401: ("OpenRouter API Key 無效或已過期，請至後台確認。", "errors.llm_key_invalid"),
    402: ("OpenRouter 帳戶額度不足，請至 openrouter.ai 儲值。", "errors.llm_provider_credits"),
    404: ("OpenRouter 找不到這個模型 ID，請至後台確認模型設定。", "errors.llm_model_missing"),
    429: ("OpenRouter 流量限制中，請稍後再試。", "errors.llm_rate_limited"),
}


def _raise_for_response(resp: requests.Response):
    """把 HTTP 錯誤翻成看得懂、而且知道該找誰處理的訊息。

    原始訊息留給稽核；展示層再依 text_key 取得後台文案。
    """
    if resp.status_code in _STATUS_ERRORS:
        message, text_key = _STATUS_ERRORS[resp.status_code]
        raise LlmError(message, text_key=text_key)
    if resp.status_code >= 300:
        # 轉址只記狀態碼，避免將 Location 或回應本文帶入錯誤訊息。
        detail = ""
        if resp.status_code >= 400:
            try:
                detail = resp.json().get("error", {}).get("message", "")
            except (ValueError, TypeError, AttributeError):
                pass
        raise LlmError(
            f"OpenRouter 回應錯誤（{resp.status_code}）{detail}".strip(),
            text_key="errors.llm_http", params={"status": resp.status_code, "detail": detail},
        )


def _post(endpoint: str, payload: dict, config: LlmConfiguration, **kwargs):
    """對 OpenRouter 送出請求，連線層的例外一律轉成 LlmError。

    讀取逾時給 300 秒：一章八千字的串流本來就要跑很久，設短了會在生成途中斷線。
    """
    try:
        return requests.post(
            endpoint, headers=_headers(config), json=payload,
            # 307／308 會將原本的 POST 本文連同會員作品一起重送。
            timeout=REQUEST_TIMEOUT, allow_redirects=False, **kwargs,
        )
    except requests.RequestException as exc:
        raise LlmError(
            f"無法連線 OpenRouter：{exc.__class__.__name__}",
            text_key="errors.llm_connection", params={"error_type": exc.__class__.__name__},
        ) from exc


class _NullRecord:
    """沒有傳 record 時的替身，讓服務層不必到處判斷 None。"""

    def request_sent(self, **kwargs):
        """沒有 record 時什麼都不做。"""

    def append_delta(self, delta):
        """沒有 record 時什麼都不做。"""

    def response_received(self, **kwargs):
        """沒有 record 時什麼都不做。"""


_NULL_RECORD = _NullRecord()


META_KEYS = ("id", "model", "provider", "finish_reason", "native_finish_reason")


def _response_meta(body: dict) -> dict:
    """從一次性回應中挑出 token 用量與 finish_reason。"""
    if not isinstance(body, dict):
        return {}
    meta = {key: body[key] for key in META_KEYS if body.get(key) is not None}
    usage = body.get("usage")
    if isinstance(usage, dict):
        meta["usage"] = usage
    choices = body.get("choices")
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        for key in ("finish_reason", "native_finish_reason"):
            if choices[0].get(key) is not None:
                meta[key] = choices[0][key]
    return meta


def _collect_stream_meta(meta: dict, event: dict) -> None:
    """串流事件散落各處的中繼資料，邊收邊補進同一份 meta。"""
    if not isinstance(event, dict):
        return
    for key in META_KEYS:
        if event.get(key) is not None:
            meta.setdefault(key, event[key])
    if isinstance(event.get("usage"), dict):
        meta["usage"] = event["usage"]
    for choice in _stream_choices(event):
        for key in ("finish_reason", "native_finish_reason"):
            if choice.get(key) is not None:
                meta[key] = choice[key]


def _stream_format_error() -> LlmError:
    return LlmError("OpenRouter 串流回應格式異常，請稍後再試。", text_key="errors.llm_stream_format")


# 允許 usage-only、心跳或停止事件沒有 choices，但不讓錯誤形狀流進業務邏輯。
def _stream_choices(event: dict) -> list[dict]:
    choices = event.get("choices")
    if choices is None:
        return []
    if not isinstance(choices, list) or any(not isinstance(choice, dict) for choice in choices):
        raise _stream_format_error()
    return choices


def _stream_events(resp: requests.Response) -> Iterator[dict]:
    """把 SSE 的 data 行逐筆讀成事件；註解行、心跳與讀不懂的行略過，讀到 [DONE] 為止。"""
    for raw_line in resp.iter_lines(decode_unicode=True):
        if not raw_line or not raw_line.startswith("data:"):
            continue
        data = raw_line[len("data:"):].strip()
        if data == "[DONE]":
            return
        try:
            event = json.loads(data)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            raise _stream_format_error()
        yield event


def _raise_for_stream_error(event: dict) -> None:
    """供應商在串流途中回報的錯誤（HTTP 狀態早已是 200）。"""
    error = event.get("error")
    if not error:
        return
    detail = error.get("message", "未知錯誤") if isinstance(error, dict) else error
    missing_detail = isinstance(error, dict) and "message" not in error
    raise LlmError(
        "模型回應中斷：" + str(detail),
        text_key="errors.llm_stream_unknown" if missing_detail else "errors.llm_stream_interrupted",
        params={} if missing_detail else {"detail": detail},
    )


def _delta_content(choice: dict) -> str:
    """這個 choice 帶來的新文字；沒有就是空字串。"""
    delta = choice.get("delta") or {}
    if not isinstance(delta, dict):
        raise _stream_format_error()
    content = delta.get("content")
    if content is not None and not isinstance(content, str):
        raise _stream_format_error()
    return content or ""


# 供應商不支援 response_format 時只重送一次。
RESPONSE_FORMAT_REJECTED = (400, 422)


JSON_OBJECT_FORMAT = {"type": "json_object"}


def _observe_cost(result, body):
    usage = body.get("usage") if isinstance(body, dict) else None
    if isinstance(usage, dict) and "cost" in usage:
        result["cost"] = usage["cost"]


class OpenRouterClient:
    """用可注入的 HTTP 傳送函式連接供應商，不依賴 Django model。"""

    def __init__(self, config: LlmConfiguration, *, post: Callable | None = None, budget: Callable | None = None):
        self.config = config
        self._budget = budget or (lambda record, model_id: nullcontext({}))
        self._post = post if post is not None else _post

    def stream_chat(
        self, model_id: str, messages: list[dict], record: CallRecord | None = None,
    ) -> Iterator[str]:
        """以串流方式呼叫 OpenRouter，逐段 yield 文字。

        record 是 audit.ai_log 的 recorder：送出的 payload、逐段收到的內容與
        供應商的中繼資料都會經它寫進 AI 呼叫記錄鏈。傳 None 就不記錄。
        """
        config = self.config
        record = record if record is not None else _NULL_RECORD
        payload = {
            "model": model_id,
            "messages": messages,
            "stream": True,
            "max_tokens": config.llm_max_tokens,
        }
        endpoint = _endpoint(config)
        record.request_sent(endpoint=endpoint, payload=payload, streaming=True)
        try:
            with (
                self._budget(record, model_id) as result,
                closing(self._post(endpoint, payload, config, stream=True)) as resp,
            ):
                record.response_received(http_status=resp.status_code)
                _raise_for_response(resp)
                # SSE 未帶 charset 時 requests 會猜 ISO-8859-1；供應商一律回 UTF-8。
                resp.encoding = "utf-8"
                meta = {}
                for event in _stream_events(resp):
                    _observe_cost(result, event)
                    _raise_for_stream_error(event)
                    _collect_stream_meta(meta, event)
                    for choice in _stream_choices(event):
                        content = _delta_content(choice)
                        if content:
                            if content.strip():
                                result["output"] = True
                            record.append_delta(content)
                            yield content
                if meta:
                    record.response_received(meta=meta)
        except requests.RequestException as exc:
            raise LlmError(
                f"OpenRouter 串流連線中斷：{exc.__class__.__name__}",
                text_key="errors.llm_stream_connection", params={"error_type": exc.__class__.__name__},
            ) from exc

    def complete_chat(
        self, model_id: str, messages: list[dict], max_tokens: int | None = None,
        record: CallRecord | None = None, response_format: dict | None = None,
    ) -> str:
        """一次性呼叫 OpenRouter，回傳完整文字（AI 擬提示用）。

        record 見 stream_chat：送出的 payload 與收回的原文都會寫進記錄鏈。
        response_format 交給供應商強制輸出格式；遇到不支援的供應商會自動拿掉重送，
        後續仍由 parse_prompt_fill 的容錯解析兜底。
        """
        config = self.config
        record = record if record is not None else _NULL_RECORD
        payload = {
            "model": model_id,
            "messages": messages,
            "max_tokens": max_tokens or config.llm_max_tokens,
        }
        if response_format:
            payload["response_format"] = response_format
        endpoint = _endpoint(config)
        record.request_sent(endpoint=endpoint, payload=payload, streaming=False)
        while True:
            with (
                self._budget(record, model_id) as result,
                closing(self._post(endpoint, payload, config)) as resp,
            ):
                record.response_received(http_status=resp.status_code)
                if "response_format" in payload and resp.status_code in RESPONSE_FORMAT_REJECTED:
                    # 移除參數後不會再進入此分支；先釋放舊 response 再發出第二次請求。
                    result["retry"] = True
                    payload = {key: value for key, value in payload.items() if key != "response_format"}
                    record.request_sent(payload=payload)
                    record.response_received(meta={"response_format_retry": True})
                    continue
                _raise_for_response(resp)
                content = self._completion_text(resp, record, result)
                result["output"] = True
                return content

    @staticmethod
    def _completion_text(resp: requests.Response, record: CallRecord, result: dict) -> str:
        """先記錄供應商原文與 metadata，再驗證可交給呼叫端的文字。"""
        try:
            body = resp.json()
            _observe_cost(result, body)
            content = body["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise LlmError("OpenRouter 回應格式異常，請稍後再試。", text_key="errors.llm_response_format") from exc
        # 原文先落袋：就算下面判定為不可用，後台仍看得到模型到底回了什麼
        record.response_received(
            text=content if isinstance(content, str) else json.dumps(content, ensure_ascii=False),
            meta=_response_meta(body),
        )
        if not isinstance(content, str) or not content.strip():
            # content 可能為 null（reasoning 模型耗盡 token、供應商安全過濾等）
            raise LlmError("模型沒有回傳可用內容，請換個模型或稍後再試。", text_key="errors.llm_empty_content")
        return content.strip()
