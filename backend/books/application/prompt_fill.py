"""四種提示補完共用的付費與稽核生命週期。

HTTP 端點先確認擁有權，再傳入資源策略。只有這裡負責預扣、LLM 失敗退款、
依實際輸出結算與組合 HTTP 回應，避免新增補完種類時漏掉一條付費路徑。
"""
from django.db import transaction
from django.http import JsonResponse

from audit.ai_log import start_call
from audit.services import set_audit_context
from core.api import api_error, json_body
from core.concurrency import SlotUnavailable, acquire_generation_slot, busy_response
from core.models import SiteConfiguration
from core.texts import site_text

from .. import services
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
from .fill_targets import PromptFillTarget


def _fill_request(request, max_supplement: int) -> dict:
    """使用畫面即時值；自動儲存的 debounce 可能尚未送出。"""
    data = json_body(request)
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
    fill = _fill_request(request, target.max_supplement)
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
        release_slot = acquire_generation_slot(request.user.pk)
    except SlotUnavailable as exc:
        return busy_response(exc)
    try:
        return _run_prompt_fill(request, target, fill, config, model)
    finally:
        release_slot()


def _run_prompt_fill(request, target: PromptFillTarget, fill: dict, config, model) -> JsonResponse:
    estimate = model.estimate_cost(SUGGEST_ESTIMATE_CHARS)
    details = {
        **target.audit_details,
        "model_id": model.pk,
        "estimated_credits": estimate,
    }
    if target.include_request_fields:
        details.update(fields=len(fill["labels"]), had_instruction=bool(fill["instruction"].strip()))
    set_audit_context(request, **target.audit_target, details=details)
    if estimate and not request.user.reserve_credits(estimate):
        return api_error(
            "insufficient_credits", site_text("dialog.insufficient_title"), 402,
            balance=request.user.credits,
        )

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
        raw = services.complete_chat(
            model.openrouter_id,
            target.messages(fill),
            config,
            max_tokens=min(config.llm_max_tokens, target.max_tokens),
            record=ai_record,
            response_format=services.JSON_OBJECT_FORMAT,
        )
        fields, supplement, extras = services.parse_prompt_fill(raw, record=ai_record)
        # 外部呼叫完成後才開交易，避免等待模型期間持有 DB 鎖；內容與帳本一起提交。
        with transaction.atomic():
            target.lock_resource()
            extras = target.usable_extras(extras)
            if not fields and not supplement and not extras:
                raise services.LlmError(services.EMPTY_FILL_ERROR, text_key="errors.llm_empty_fields")
            before_settings = capture(target.resource, target.target_type)
            rows = target.apply(fields, supplement, extras)
            cost = min(model.cost_for_chars(_fill_chars(fields, supplement, extras)), estimate)
            action = target.action()
            if estimate:
                request.user.settle_credits(estimate, cost, action, model.name)
            elif cost:
                request.user.add_credits(-cost, action, model.name)
            record_change(target, before_settings, cost)
    except services.LlmError as exc:
        if estimate:
            request.user.settle_credits(estimate, 0, "")
        ai_record.failed(exc, charged_credits=0)
        return api_error("llm_error", services.llm_error_message(exc), 502)
    except Exception as exc:
        # 寫入或結算失敗已退出 atomic 並回滾；退預扣後保留原本的錯誤種類。
        if estimate:
            request.user.settle_credits(estimate, 0, "")
        ai_record.failed(exc, charged_credits=0)
        raise

    ai_record.finish(charged_credits=cost, meta={"fields": len(fields), **target.record_meta(extras)})
    note_key = target.note_key(fill)
    note = site_text(note_key, cost=cost) if cost else site_text(note_key + "_free")
    set_audit_context(
        request,
        **target.audit_target,
        details={
            **target.audit_details,
            "model_id": model.pk,
            "charged_credits": cost,
            "balance_after": request.user.credits,
            "fields": len(rows),
        },
    )
    return JsonResponse(
        {
            "details": rows,
            **target.response_fields(),
            "balance": request.user.credits,
            "note": note,
        },
        status=201,
    )
