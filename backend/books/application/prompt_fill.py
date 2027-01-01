"""四種提示補完共用的付費與稽核生命週期。

HTTP 端點先確認擁有權，再傳入資源策略。只有這裡負責預扣、LLM 失敗退款、
依實際輸出結算與組合 HTTP 回應，避免新增補完種類時漏掉一條付費路徑。
"""
from typing import NamedTuple

from django.db import transaction
from django.http import JsonResponse

from accounts.models import CreditReservation
from accounts.reservations import ReservationClosed, refund, reserve, settle
from audit.ai_log import start_call
from audit.services import set_audit_context
from core.api import api_error, json_body
from core.concurrency import SlotUnavailable, acquire_generation_slot, busy_response
from core.models import SiteConfiguration
from core.texts import site_text

from .. import services
from ..field_versions import check_fields, field_values, field_versions
from ..setting_history import capture, record_change
from ..utils import (
    MAX_AI_INSTRUCTION_CHARS,
    MAX_PROMPT_DETAIL_LABEL_CHARS,
    MAX_PROMPT_DETAIL_VALUE_CHARS,
    MAX_PROMPT_DETAILS,
    SUGGEST_ESTIMATE_CHARS,
    count_chars,
    suggest_model_for,
)
from .fill_targets import FillRequest, PromptFillTarget


class _SavedFill(NamedTuple):
    """寫進資源的補完結果與這一次的實扣。"""

    rows: list[dict]
    extras: dict
    cost: int
    versions: dict


class _FillConflict(Exception):
    """作者已更新補完對象，將衝突資訊交還編輯器。"""

    def __init__(self, response: JsonResponse):
        self.response = response


def _check_target(request, target: PromptFillTarget, data: dict) -> dict:
    """在短交易內重讀即將被取代的欄位。命名欄位由 usable_extras 另行保護。"""
    target.refresh_resource(request)
    names = ("prompt_details", target.supplement_field)
    current = field_values(target.resource, names)
    conflict = check_fields(target.resource, data, names, current=current)
    if conflict is not None:
        raise _FillConflict(conflict)
    return current


def _fill_request(data: dict, max_supplement: int) -> FillRequest:
    """使用畫面即時值；自動儲存的 debounce 可能尚未送出。"""
    raw_labels = data.get("labels")
    raw_values = data.get("values")
    labels, values = [], []
    if isinstance(raw_labels, list):
        for index, label in enumerate(raw_labels[:MAX_PROMPT_DETAILS]):
            labels.append(str(label)[:MAX_PROMPT_DETAIL_LABEL_CHARS].strip())
            raw = (
                raw_values[index]
                if isinstance(raw_values, list) and index < len(raw_values)
                else ""
            )
            values.append(str(raw)[:MAX_PROMPT_DETAIL_VALUE_CHARS])
    return {
        "labels": labels,
        "values": values,
        "supplement": str(data.get("supplement", ""))[:max_supplement],
        "instruction": str(data.get("instruction", "")),
    }


def _fill_chars(rows, supplement, extras) -> int:
    """按欄位、補充與額外名稱內容計費，不計 JSON 結構字元。"""
    written = "".join(f"{row['label']}{row['value']}" for row in rows)
    return count_chars(written + supplement + "".join(extras.values()))


def run_prompt_fill(request, target: PromptFillTarget) -> JsonResponse:
    """依序執行預扣、生成、儲存、結算；策略只處理資源差異。"""
    data = json_body(request)
    fill = _fill_request(data, target.max_supplement)
    if len(fill["instruction"]) > MAX_AI_INSTRUCTION_CHARS:
        return api_error(
            "instruction_too_long",
            site_text("dialog.ai_fill_too_long", limit=MAX_AI_INSTRUCTION_CHARS),
            400,
        )
    config = SiteConfiguration.get()
    model = suggest_model_for(target.book)
    if model is None:
        return api_error("no_model", site_text("errors.no_model"), 400)
    # 補完是一次性的模型呼叫，也佔執行緒；名額滿時不預扣、不留稽核。
    try:
        release_slot = acquire_generation_slot(request.user.pk, request)
    except SlotUnavailable as exc:
        return busy_response(exc)
    try:
        return _run_prompt_fill(request, target, data, fill, config, model)
    except _FillConflict as exc:
        return exc.response
    finally:
        release_slot()


def _request_details(target: PromptFillTarget, fill: FillRequest, model, estimate: int) -> dict:
    """開始補完時留給稽核的明細；作者填了幾欄、有沒有下指示只在資源策略要求時才記。"""
    details = {**target.audit_details, "model_id": model.pk, "estimated_credits": estimate}
    if target.include_request_fields:
        details.update(fields=len(fill["labels"]), had_instruction=bool(fill["instruction"].strip()))
    return details


def _ask_model(target: PromptFillTarget, fill: FillRequest, config, model, ai_record):
    """向模型要一份補完，回傳解析後的（欄位, 補充, 額外名稱）。"""
    raw = services.complete_chat(
        model.openrouter_id,
        target.messages(fill),
        config,
        max_tokens=min(config.llm_max_tokens, target.max_tokens),
        record=ai_record,
        response_format=services.JSON_OBJECT_FORMAT,
    )
    return services.parse_prompt_fill(raw, record=ai_record)


def _save_fill(
    request, target: PromptFillTarget, model, hold: CreditReservation, versions, fields, supplement, extras,
) -> _SavedFill:
    """重讀資源後寫入補完並結算；內容、帳本與設定歷程一起提交。"""
    with transaction.atomic():
        original = target.resource
        _check_target(request, target, {"expected_versions": versions})
        # 作者等候期間主動清空的名稱或摘要，雖然可補，也不應重填或計費。
        extras = {
            key: value for key, value in target.usable_extras(extras).items()
            if getattr(original, key) == getattr(target.resource, key)
        }
        if not fields and not supplement and not extras:
            raise services.LlmError(services.EMPTY_FILL_ERROR, text_key="errors.llm_empty_fields")
        before_settings = capture(target.resource, target.target_type)
        rows = target.apply(fields, supplement, extras)
        cost = min(model.cost_for_chars(_fill_chars(fields, supplement, extras)), hold.amount)
        settle(request.user, hold, cost, target.action(), model.name)
        record_change(target, before_settings, cost)
        changed = (*versions, *extras) if fields or supplement else tuple(extras)
        return _SavedFill(rows, extras, cost, field_versions(target.resource, changed))


def _run_prompt_fill(request, target: PromptFillTarget, data, fill: FillRequest, config, model) -> JsonResponse:
    user = request.user
    estimate = model.estimate_cost(SUGGEST_ESTIMATE_CHARS)
    set_audit_context(
        request, **target.audit_target, details=_request_details(target, fill, model, estimate),
    )
    with transaction.atomic():
        current = _check_target(request, target, data)
        versions = field_versions(target.resource, current.keys(), current=current)
        hold = reserve(user, estimate, "prompt_fill")
        if hold is None:
            return api_error(
                "insufficient_credits", site_text("dialog.insufficient_title"), 402,
                balance=user.credits,
            )
        with transaction.atomic():
            ai_record = start_call(
                request=request,
                purpose=target.purpose,
                model=model,
                target_type=target.target_type,
                target_id=target.resource.pk,
                target_repr=target.record_repr,
                estimated_credits=estimate,
            )
    try:
        fields, supplement, extras = _ask_model(target, fill, config, model, ai_record)
        # 外部呼叫完成後才開交易，避免等待模型期間持有 DB 鎖。
        saved = _save_fill(request, target, model, hold, versions, fields, supplement, extras)
    except Exception as exc:
        # 寫入或結算失敗已退出 atomic 並回滾；退預扣後保留原本的錯誤種類。
        refund(user, hold)
        ai_record.failed(exc, charged_credits=0)
        if isinstance(exc, services.LlmError):
            return api_error("llm_error", services.llm_error_message(exc), 502)
        if isinstance(exc, ReservationClosed):
            user.refresh_from_db(fields=["credits"])
            return api_error("reservation_closed", site_text("gen.reservation_closed"), 409, balance=user.credits)
        raise

    ai_record.finish(
        charged_credits=saved.cost, meta={"fields": len(fields), **target.record_meta(saved.extras)},
    )
    versioned = "expected_versions" in data or "expected_fields" in data
    return _filled_response(request, target, fill, model, saved, versioned=versioned)


def _filled_response(
    request, target: PromptFillTarget, fill: FillRequest, model, saved: _SavedFill, *, versioned: bool,
) -> JsonResponse:
    """補完已寫入：把實扣與餘額留給稽核，並回給畫面新的欄位。"""
    note = site_text(target.note_key(fill), cost=saved.cost)
    balance = request.user.credits
    set_audit_context(
        request,
        **target.audit_target,
        details={
            **target.audit_details,
            "model_id": model.pk,
            "charged_credits": saved.cost,
            "balance_after": balance,
            "fields": len(saved.rows),
        },
    )
    return JsonResponse(
        {
            "details": saved.rows,
            **({"field_versions": saved.versions} if versioned else {}),
            **target.response_fields(),
            "balance": balance,
            "note": note,
        },
        status=201,
    )
