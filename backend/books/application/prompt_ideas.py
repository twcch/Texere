"""構想建議的原子預扣、同脈絡重用與生成權生命週期。"""
import hashlib
import json
import logging
import re
import time
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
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
# 搶收據遇到鎖定衝突時最多嘗試幾次。
_CLAIM_ATTEMPTS = 4
_CONTEXT_VERSION = re.compile(r"[0-9a-f]{64}")


class _InsufficientCredits(Exception):
    pass


class _RequestInvalid(Exception):
    """請求欄位不合規格，或與先前同一把鑰匙的請求對不上。"""


class _InstructionTooLong(Exception):
    pass


def _idea_error(code, message, status, *, billing_state="not_charged", **extra):
    """帳務狀態只根據已提交的收據，不能從一般模型錯誤推定退款。"""
    return api_error(code, message, status, billing_state=billing_state, **extra)


def _request_key(raw):
    """鑰匙只收 "auto" 或 UUID；回正規化後的字串，不合規格回 None。"""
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


@dataclass(frozen=True)
class _IdeaRequest:
    """一次構想請求：為誰構思，以及用來辨認重送的幾把鑰匙。"""

    request: Any
    book: Any
    resource: Any
    scope: str
    instruction: str
    # 同一把 request_key 永遠對到同一份收據；"auto" 表示依脈絡內容去重。
    request_key: str
    # 前端每送出一次就換一把；同一把重送時回原本那一份，不再扣款。
    attempt_key: str | None
    # 前端指名要哪一份脈絡的結果（context_version）。
    version: str | None

    @classmethod
    def parse(cls, request, book, resource, scope, data) -> "_IdeaRequest":
        instruction = data.get("instruction", "")
        request_key = _request_key(data.get("request_key", "auto"))
        attempt_key = _request_key(data["attempt_key"]) if "attempt_key" in data else None
        if (not isinstance(instruction, str) or request_key is None
                or ("attempt_key" in data and attempt_key in (None, "auto"))):
            raise _RequestInvalid
        if len(instruction) > MAX_AI_INSTRUCTION_CHARS:
            raise _InstructionTooLong
        version = data.get("context_version")
        if version is not None and (not isinstance(version, str) or _CONTEXT_VERSION.fullmatch(version) is None):
            raise _RequestInvalid
        return cls(request, book, resource, scope, instruction, request_key, attempt_key, version)

    @property
    def user(self):
        return self.request.user

    @property
    def identity(self) -> dict:
        """收據的歸屬：誰、哪本書的哪個對象、哪一把 request_key。"""
        return {
            "user": self.user, "book": self.book, "scope": self.scope,
            "resource_id": self.resource.pk, "request_key": self.request_key,
        }

    @property
    def target_type(self) -> str:
        return "book" if self.scope == "global" else self.scope


def _attempt_batch(user, attempt_key, identity):
    """這把 attempt_key 先前綁定的收據；綁的是別的對象時視為不合法的重送。"""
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
    """把這把 attempt_key 綁到收據上；同一把鑰匙已先綁了別份時，回先綁的那一份。"""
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


def _receipt_filter(lookup: dict) -> dict:
    """指名 request_key 的請求不看脈絡：同一把鑰匙永遠對到同一份收據。"""
    if lookup["request_key"] == "auto":
        return lookup
    return {key: value for key, value in lookup.items() if key != "context_hash"}


def _existing_receipt(user, lookup, attempt_key):
    """同一次嘗試或同一份脈絡已經有收據時回它，沒有回 None。"""
    original = _attempt_batch(user, attempt_key, lookup)
    if original is not None:
        return original
    batch = PromptIdeaBatch.objects.filter(**_receipt_filter(lookup)).first()
    if batch is None:
        return None
    return _bind_attempt(user, attempt_key, batch, lookup)


def _claim(user, lookup, model, estimate, attempt_key=None):
    """只有建立唯一收據的請求能預扣與呼叫模型；鎖定衝突不建立第二份。

    回傳（收據, 是不是這個請求建立的）。
    """
    for attempt in range(_CLAIM_ATTEMPTS):
        try:
            with transaction.atomic():
                existing = _existing_receipt(user, lookup, attempt_key)
                if existing is not None:
                    return existing, False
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
            existing = _existing_receipt(user, lookup, attempt_key)
            if existing is None:
                raise
            return existing, False
        except OperationalError as error:
            if not is_lock_conflict(error) or attempt == _CLAIM_ATTEMPTS - 1:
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


def expired_ideas(user=None):
    rows = PromptIdeaBatch.objects.filter(
        status=PromptIdeaBatch.Status.PENDING, started_at__lt=timezone.now() - IDEA_LEASE,
    )
    if user is not None:
        rows = rows.filter(user_id=user.pk)
    return rows.order_by("started_at", "pk")


def expire_idea(user, batch):
    return _fail(user, batch, code="ideas_expired", message=site_text("ideas.expired"), expired=True)


def recover_stale_idea_batches(user, limit=100):
    """會員重回工作台時退回中斷且過期的預扣，包含已刪作品的批次。"""
    recovered = 0
    for batch in list(expired_ideas(user)[:limit]):
        try:
            recovered += int(expire_idea(user, batch))
        except OperationalError as error:
            if not is_lock_conflict(error):
                raise
            break
    return recovered


def _ready(user, batch, *, cached):
    """已完成的收據：重送拿到的是同一份構想，不再扣款。"""
    user.refresh_from_db(fields=["credits"])
    return JsonResponse({
        "status": "ready", "ideas": batch.ideas, "balance": user.credits,
        "cost": batch.charged_credits, "cached": cached, "context_version": batch.context_hash,
        "billing_state": "charged",
    }, status=200 if cached else 201)


def _replay(user, batch):
    """照收據目前的狀態回應：完成、失敗（已退款）或仍在進行；過期的先收回。"""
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


def _audit(asked: _IdeaRequest, batch, *, cached: bool) -> None:
    scope, resource = asked.scope, asked.resource
    set_audit_context(
        asked.request, category=ActivityLog.Category.AI, action="ai.prompt_ideas_requested",
        description="取得 AI 構想建議", target_type=asked.target_type,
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
    except _InstructionTooLong:
        return _idea_error(
            "instruction_too_long", site_text("dialog.ai_fill_too_long", limit=MAX_AI_INSTRUCTION_CHARS), 400,
        )
    except OperationalError as error:
        if not is_lock_conflict(error):
            raise
        return _idea_error("ideas_busy", site_text("ideas.busy"), 503, billing_state="unknown")


def _earlier_receipt(asked: _IdeaRequest):
    """不必重組脈絡就認得出來的舊收據：同一次嘗試、前端指名的脈絡版本，或同一把 request_key。"""
    user, identity, version = asked.user, asked.identity, asked.version
    original = _attempt_batch(user, asked.attempt_key, identity)
    if original is not None:
        if version is not None and version != original.context_hash:
            raise _RequestInvalid
        return original
    if version is not None:
        frozen = PromptIdeaBatch.objects.filter(**identity, context_hash=version).first()
        if frozen is None:
            raise _RequestInvalid
        frozen = _bind_attempt(user, asked.attempt_key, frozen, identity)
        if frozen.context_hash != version:
            raise _RequestInvalid
        return frozen
    if asked.request_key != "auto":
        frozen = PromptIdeaBatch.objects.filter(**identity).first()
        if frozen is not None:
            return _bind_attempt(user, asked.attempt_key, frozen, identity)
    return None


def _replay_cached(asked: _IdeaRequest, batch):
    _audit(asked, batch, cached=True)
    return _replay(asked.user, batch)


def _run_prompt_ideas(request, *, book, resource, scope, data):
    """只取得五份候選構想；不改動書名、提示、正文、角色或物件。"""
    asked = _IdeaRequest.parse(request, book, resource, scope, data)
    user = asked.user
    earlier = _earlier_receipt(asked)
    if earlier is not None:
        return _replay_cached(asked, earlier)

    model = suggest_model_for(book)
    if model is None:
        return _idea_error("no_model", site_text("errors.no_model"), 400)
    config = SiteConfiguration.get()
    max_tokens = min(config.llm_max_tokens, IDEA_MAX_TOKENS)
    messages = build_idea_messages(book, resource, scope, asked.instruction)
    lookup = {**asked.identity, "context_hash": _context_hash(messages, model, max_tokens)}
    existing = PromptIdeaBatch.objects.filter(**lookup).first()
    if existing is not None:
        return _replay_cached(asked, _bind_attempt(user, asked.attempt_key, existing, asked.identity))
    if not config.openrouter_api_key or not config.openrouter_api_key.strip():
        return _idea_error("no_api_key", site_text("errors.no_api_key"), 400)
    try:
        batch, owned = _claim(
            user, lookup, model, model.estimate_cost(IDEA_ESTIMATE_CHARS), attempt_key=asked.attempt_key,
        )
    except _InsufficientCredits:
        user.refresh_from_db(fields=["credits"])
        return _idea_error(
            "insufficient_credits", site_text("dialog.insufficient_title"), 402, balance=user.credits,
        )
    except OperationalError as error:
        if not is_lock_conflict(error):
            raise
        return _idea_error("ideas_busy", site_text("ideas.busy"), 503, billing_state="unknown")
    _audit(asked, batch, cached=not owned)
    if not owned:
        return _replay(user, batch)
    return _generate(asked, batch, model, config, messages, max_tokens)


def _generate(asked: _IdeaRequest, batch, model, config, messages, max_tokens):
    """持有收據的請求呼叫模型；失敗一律記在收據上並退款，再照收據回應。"""
    user = asked.user
    record = start_call(
        request=asked.request, purpose=AiCallLog.Purpose.PROMPT_IDEAS, model=model,
        target_type=asked.target_type, target_id=asked.resource.pk,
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
        completed = _finish(user, batch, ideas, cost, asked.scope)
    except services.LlmError as error:
        record.failed(error)
        invalid = error.text_key == "ideas.invalid"
        _fail(
            user, batch, code="ideas_invalid" if invalid else "llm_error",
            message=services.llm_error_message(error) if error.text_key else site_text("ideas.failed"),
        )
        return _replay(user, batch)
    except Exception as error:
        record.failed(error)
        logger.exception("Unable to complete prompt idea batch %s", batch.pk)
        _fail(user, batch, code="ideas_failed", message=site_text("ideas.failed"))
        return _replay(user, batch)
    if not completed:
        record.failed(services.LlmError("構想批次已過期或作品已刪除。", text_key="ideas.expired"))
        return _replay(user, batch)
    record.finish(charged_credits=cost, meta={"ideas": len(ideas), "batch_id": batch.pk})
    _audit(asked, batch, cached=False)
    return _ready(user, batch, cached=False)
