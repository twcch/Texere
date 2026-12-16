"""構想建議的原子預扣、同脈絡重用與生成權生命週期。"""
import hashlib
import json
import logging
import re
import time
from datetime import timedelta
from uuid import UUID

from django.db import IntegrityError, OperationalError, transaction
from django.http import JsonResponse
from django.utils import timezone

from audit.ai_log import start_call
from audit.models import ActivityLog, AiCallLog
from audit.services import set_audit_context
from core.api import api_error
from core.db_errors import is_lock_conflict
from core.models import SiteConfiguration
from core.texts import site_text

from .. import services
from ..idea_models import PromptIdeaAttempt, PromptIdeaBatch
from ..llm.ideas import build_idea_messages, parse_ideas
from ..utils import MAX_AI_INSTRUCTION_CHARS, count_chars, suggest_model_for

logger = logging.getLogger(__name__)
IDEA_ESTIMATE_CHARS = 1_800
IDEA_MAX_TOKENS = 4_096
IDEA_LEASE = timedelta(minutes=15)


class _InsufficientCredits(Exception):
    pass


class _RequestInvalid(Exception):
    pass


def _idea_error(code, message, status, *, billing_state="not_charged", **extra):
    """帳務狀態只根據已提交的收據，不能從一般模型錯誤推定退款。"""
    return api_error(code, message, status, billing_state=billing_state, **extra)


def _request_key(raw):
    if raw == "auto":
        return "auto"
    if not isinstance(raw, str) or len(raw) > 64:
        return None
    try:
        return str(UUID(raw))
    except (ValueError, AttributeError, TypeError):
        return None


def _context_hash(messages, model, max_tokens):
    payload = [messages, model.pk, model.openrouter_id, max_tokens]
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _attempt_batch(user, attempt_key, identity):
    if attempt_key is None:
        return None
    attempt = PromptIdeaAttempt.objects.filter(user=user, attempt_key=attempt_key).select_related("batch").first()
    if attempt is None:
        return None
    batch = attempt.batch
    if (batch.book_id, batch.scope, batch.resource_id, batch.request_key) != (
        identity["book"].pk, identity["scope"], identity["resource_id"], identity["request_key"],
    ):
        raise _RequestInvalid
    return batch


def _bind_attempt(user, attempt_key, batch, identity):
    if attempt_key is None:
        return batch
    try:
        with transaction.atomic():
            original = _attempt_batch(user, attempt_key, identity)
            if original is not None:
                return original
            PromptIdeaAttempt.objects.create(user=user, attempt_key=attempt_key, batch=batch)
            return batch
    except IntegrityError:
        original = _attempt_batch(user, attempt_key, identity)
        if original is None:
            raise
        return original


def _claim(user, lookup, model, estimate, attempt_key=None):
    """只有建立唯一收據的請求能預扣與呼叫模型；鎖定衝突不建立第二份。"""
    for attempt in range(4):
        try:
            with transaction.atomic():
                original = _attempt_batch(user, attempt_key, lookup)
                if original is not None:
                    return original, False
                matching = lookup if lookup["request_key"] == "auto" else {
                    key: value for key, value in lookup.items() if key != "context_hash"
                }
                batch = PromptIdeaBatch.objects.filter(**matching).first()
                if batch is not None:
                    return _bind_attempt(user, attempt_key, batch, lookup), False
                batch = PromptIdeaBatch.objects.create(
                    **lookup, model_ref=model.openrouter_id, model_name=model.name,
                    estimated_credits=estimate,
                )
                if not user.reserve_credits(estimate):
                    raise _InsufficientCredits
                if attempt_key is not None:
                    PromptIdeaAttempt.objects.create(user=user, attempt_key=attempt_key, batch=batch)
                return batch, True
        except IntegrityError:
            # 唯一約束的輸家重查贏家的同一份收據。
            original = _attempt_batch(user, attempt_key, lookup)
            if original is not None:
                return original, False
            batch = PromptIdeaBatch.objects.filter(**matching).first()
            if batch is not None:
                return _bind_attempt(user, attempt_key, batch, lookup), False
            raise
        except OperationalError as error:
            if not is_lock_conflict(error) or attempt == 3:
                raise
            time.sleep(0.03 * (attempt + 1))


def _fail(user, batch, *, code, message, status=502, expired=False):
    """失敗旗標與退款一起提交；重送、過期及晚回結果只能退款一次。"""
    with transaction.atomic():
        claim = PromptIdeaBatch.objects.filter(
            pk=batch.pk, status=PromptIdeaBatch.Status.PENDING, claim_token=batch.claim_token,
        )
        if expired:
            claim = claim.filter(started_at__lt=timezone.now() - IDEA_LEASE)
        changed = bool(claim.update(
            status=PromptIdeaBatch.Status.FAILED, completed_at=timezone.now(),
            error_code=code, error_message=message[:500], error_status=status,
        ))
        if changed:
            user.settle_credits(batch.estimated_credits, 0, "")
    batch.refresh_from_db()
    return changed


def recover_stale_idea_batches(user, limit=100):
    """會員重回工作台時退回中斷且過期的預扣，包含已刪作品的批次。"""
    batches = list(PromptIdeaBatch.objects.filter(
        user=user, status=PromptIdeaBatch.Status.PENDING,
        started_at__lt=timezone.now() - IDEA_LEASE,
    ).order_by("started_at", "pk")[:limit])
    recovered = 0
    for batch in batches:
        try:
            recovered += int(_fail(
                user, batch, code="ideas_expired", message=site_text("ideas.expired"), expired=True,
            ))
        except OperationalError as error:
            if not is_lock_conflict(error):
                raise
            break
    return recovered


def _ready(user, batch, *, cached):
    user.refresh_from_db(fields=["credits"])
    return JsonResponse({
        "status": "ready", "ideas": batch.ideas, "balance": user.credits,
        "cost": batch.charged_credits, "cached": cached, "context_version": batch.context_hash,
        "billing_state": "charged",
    }, status=200 if cached else 201)


def _replay(user, batch):
    if batch.status == PromptIdeaBatch.Status.PENDING:
        _fail(user, batch, code="ideas_expired", message=site_text("ideas.expired"), expired=True)
    if batch.status == PromptIdeaBatch.Status.SUCCEEDED:
        return _ready(user, batch, cached=True)
    user.refresh_from_db(fields=["credits"])
    if batch.status == PromptIdeaBatch.Status.FAILED:
        return _idea_error(
            batch.error_code or "ideas_failed", batch.error_message or site_text("ideas.failed"),
            batch.error_status, balance=user.credits, billing_state="refunded",
        )
    response = JsonResponse({
        "status": "pending", "ideas": [], "balance": user.credits,
        "cost": 0, "cached": True, "context_version": batch.context_hash,
        "billing_state": "reserved",
    }, status=202)
    response["Retry-After"] = "2"
    return response


def _finish(user, batch, ideas, cost, scope):
    """模型回應後，持有同一 token 的有效批次才保存結果及結算。"""
    with transaction.atomic():
        updated = PromptIdeaBatch.objects.filter(
            pk=batch.pk, status=PromptIdeaBatch.Status.PENDING, claim_token=batch.claim_token,
            book__isnull=False, started_at__gte=timezone.now() - IDEA_LEASE,
        ).update(
            status=PromptIdeaBatch.Status.SUCCEEDED, ideas=ideas,
            charged_credits=cost, completed_at=timezone.now(),
        )
        if updated:
            scope_label = PromptIdeaBatch.Scope(scope).label
            user.settle_credits(
                batch.estimated_credits, cost, site_text("tx.prompt_ideas", scope=scope_label), batch.model_name,
            )
    batch.refresh_from_db()
    if not updated and batch.status == PromptIdeaBatch.Status.PENDING:
        if batch.book_id is None:
            _fail(user, batch, code="ideas_failed", message=site_text("ideas.failed"))
        else:
            _fail(user, batch, code="ideas_expired", message=site_text("ideas.expired"), expired=True)
    return bool(updated)


def _audit(request, batch, scope, resource, *, cached):
    set_audit_context(
        request, category=ActivityLog.Category.AI, action="ai.prompt_ideas_requested",
        description="取得 AI 構想建議", target_type="book" if scope == "global" else scope,
        target_id=resource.pk, target_repr=f"{'作品' if scope == 'global' else scope} #{resource.pk}",
        details={
            "batch_id": batch.pk, "scope": scope, "cached": cached,
            "estimated_credits": batch.estimated_credits, "charged_credits": batch.charged_credits,
        },
    )


def run_prompt_ideas(request, *, book, resource, scope, data):
    try:
        return _run_prompt_ideas(request, book=book, resource=resource, scope=scope, data=data)
    except _RequestInvalid:
        return _idea_error("ideas_request_invalid", site_text("ideas.request_invalid"), 400)
    except OperationalError as error:
        if not is_lock_conflict(error):
            raise
        return _idea_error("ideas_busy", site_text("ideas.busy"), 503, billing_state="unknown")


def _run_prompt_ideas(request, *, book, resource, scope, data):
    """只取得五份候選構想；不改動書名、提示、正文、角色或物件。"""
    instruction = data.get("instruction", "")
    request_key = _request_key(data.get("request_key", "auto"))
    attempt_key = _request_key(data["attempt_key"]) if "attempt_key" in data else None
    if (not isinstance(instruction, str) or request_key is None
            or ("attempt_key" in data and attempt_key in (None, "auto"))):
        return _idea_error("ideas_request_invalid", site_text("ideas.request_invalid"), 400)
    if len(instruction) > MAX_AI_INSTRUCTION_CHARS:
        return _idea_error(
            "instruction_too_long", site_text("dialog.ai_fill_too_long", limit=MAX_AI_INSTRUCTION_CHARS), 400,
        )
    identity = {
        "user": request.user, "book": book, "scope": scope,
        "resource_id": resource.pk, "request_key": request_key,
    }
    version = data.get("context_version")
    if version is not None and (not isinstance(version, str) or re.fullmatch(r"[0-9a-f]{64}", version) is None):
        raise _RequestInvalid
    original = _attempt_batch(request.user, attempt_key, identity)
    if original is not None:
        if version is not None and version != original.context_hash:
            raise _RequestInvalid
        _audit(request, original, scope, resource, cached=True)
        return _replay(request.user, original)
    if version is not None:
        frozen = PromptIdeaBatch.objects.filter(**identity, context_hash=version).first()
        if frozen is None:
            return _idea_error("ideas_request_invalid", site_text("ideas.request_invalid"), 400)
        frozen = _bind_attempt(request.user, attempt_key, frozen, identity)
        if frozen.context_hash != version:
            raise _RequestInvalid
        _audit(request, frozen, scope, resource, cached=True)
        return _replay(request.user, frozen)
    if request_key != "auto":
        frozen = PromptIdeaBatch.objects.filter(**identity).first()
        if frozen is not None:
            frozen = _bind_attempt(request.user, attempt_key, frozen, identity)
            _audit(request, frozen, scope, resource, cached=True)
            return _replay(request.user, frozen)
    model = suggest_model_for(book)
    if model is None:
        return _idea_error("no_model", site_text("errors.no_model"), 400)
    config = SiteConfiguration.get()
    max_tokens = min(config.llm_max_tokens, IDEA_MAX_TOKENS)
    messages = build_idea_messages(book, resource, scope, instruction)
    lookup = {**identity, "context_hash": _context_hash(messages, model, max_tokens)}
    existing = PromptIdeaBatch.objects.filter(**lookup).first()
    if existing is not None:
        existing = _bind_attempt(request.user, attempt_key, existing, identity)
        _audit(request, existing, scope, resource, cached=True)
        return _replay(request.user, existing)
    if not config.openrouter_api_key or not config.openrouter_api_key.strip():
        return _idea_error("no_api_key", site_text("errors.no_api_key"), 400)
    try:
        batch, owned = _claim(
            request.user, lookup, model, model.estimate_cost(IDEA_ESTIMATE_CHARS), attempt_key=attempt_key,
        )
    except _InsufficientCredits:
        request.user.refresh_from_db(fields=["credits"])
        return _idea_error(
            "insufficient_credits", site_text("dialog.insufficient_title"), 402, balance=request.user.credits,
        )
    except OperationalError as error:
        if not is_lock_conflict(error):
            raise
        return _idea_error("ideas_busy", site_text("ideas.busy"), 503, billing_state="unknown")
    _audit(request, batch, scope, resource, cached=not owned)
    if not owned:
        return _replay(request.user, batch)

    record = start_call(
        request=request, purpose=AiCallLog.Purpose.PROMPT_IDEAS, model=model,
        target_type="book" if scope == "global" else scope, target_id=resource.pk,
        target_repr=f"構想建議 #{batch.pk}", estimated_credits=batch.estimated_credits,
    )
    try:
        raw = services.complete_chat(
            model.openrouter_id, messages, config, max_tokens=max_tokens,
            record=record, response_format=services.JSON_OBJECT_FORMAT,
        )
        ideas = parse_ideas(raw, record=record)
        written = "".join(str(idea[field]) for idea in ideas for field in ("title", "text", "reason"))
        cost = min(model.cost_for_chars(count_chars(written)), batch.estimated_credits)
        completed = _finish(request.user, batch, ideas, cost, scope)
    except services.LlmError as error:
        record.failed(error)
        invalid = error.text_key == "ideas.invalid"
        _fail(
            request.user, batch, code="ideas_invalid" if invalid else "llm_error",
            message=services.llm_error_message(error) if error.text_key else site_text("ideas.failed"),
        )
        return _replay(request.user, batch)
    except Exception as error:
        record.failed(error)
        logger.exception("Unable to complete prompt idea batch %s", batch.pk)
        _fail(request.user, batch, code="ideas_failed", message=site_text("ideas.failed"))
        return _replay(request.user, batch)
    if not completed:
        record.failed(services.LlmError("構想批次已過期或作品已刪除。", text_key="ideas.expired"))
        return _replay(request.user, batch)
    record.finish(charged_credits=cost, meta={"ideas": len(ideas), "batch_id": batch.pk})
    _audit(request, batch, scope, resource, cached=False)
    return _ready(request.user, batch, cached=False)
