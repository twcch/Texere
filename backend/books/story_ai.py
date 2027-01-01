"""長篇助手的免費預覽、限價確認與結算。外部請求全程不持有 SQLite 寫鎖。"""
import hashlib
import json
import uuid
from dataclasses import asdict

from django.contrib.auth.decorators import login_required
from django.core import signing
from django.db import transaction
from django.http import Http404, JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from audit.ai_log import start_call
from audit.models import AiCallLog
from core.api import api_error, clean_id, json_body
from core.concurrency import SlotUnavailable, acquire_generation_slot, busy_response
from core.models import SiteConfiguration
from core.prompt_defaults import SELECTION_EDIT, STORY_REVIEW
from core.prompts import system_prompt
from core.texts import site_text

from . import services
from .application.generation.plan import GenerationRejected, plan_generation
from .generation_tasks import generation_speeds
from .idea_context import idea_story_context
from .llm.parsers import strip_code_fence
from .models import Chapter
from .recaps import recap_context
from .story_memory import active_memory
from .story_models import StoryRun
from .utils import MAX_CHAPTER_CONTENT_CHARS, count_chars, own_chapter, suggest_model_for

EDIT_MODES = {"polish": "潤飾文句", "expand": "擴寫細節", "trim": "精簡縮寫", "tone": "改變語氣"}
REVIEW = AiCallLog.Purpose.STORY_REVIEW
EDIT = AiCallLog.Purpose.SELECTION_EDIT


@login_required
@never_cache
@require_POST
def preview(request, book_id, chapter_id):
    """沿用正式生成計畫，收集真正入選的資料。沒有 API 金鑰也可預覽。"""
    chapter = own_chapter(request, book_id, chapter_id)
    try:
        plan = plan_generation(request, chapter, preview=True)
        sources = {}
        brief = plan.brief(sources=sources)
    except GenerationRejected as exc:
        return api_error(exc.code, exc.message, exc.status, **exc.extra)
    return JsonResponse({
        "model": plan.model.name, "mode": plan.mode.name, "smart": plan.book.smart_context,
        "ms_per_char": generation_speeds(request.user, [plan.model]).get(plan.model.pk),
        "target": plan.target_chars, "input_chars": sum(len(m["content"]) for m in brief.messages),
        "segments": len(brief.beats) or 1, "characters": [c.name for c in plan.characters],
        "cost": {**asdict(plan.estimates), "total": plan.estimates.total},
        "balance": request.user.credits, "configured": bool(plan.config.openrouter_api_key), **sources,
    })


class InvalidInput(Exception):
    pass


class Changed(Exception):
    pass


class NoCredit(Exception):
    pass


def _review(chapter):
    book = chapter.book
    # 章節規劃、鄰章節錄和設定沿用已有的長篇預算，再帶入新鮮的摘要和焦點章正文。
    content = chapter.content
    if len(content) > 16000:
        content = content[:8000] + "\n…（中段略）…\n" + content[-8000:]
    if not content.strip():
        raise InvalidInput
    resolved = book.threads.filter(resolved=True).values_list("text", flat=True)[:8]
    return "\n\n".join([
        idea_story_context(book, chapter, "chapter"), recap_context(book, chapter),
        active_memory(book, chapter, None),
        "作者已標記回收的伏筆，請排除：" + "、".join(resolved),
        f"請重點對照本章正文（{chapter.prompt_no}）：\n{content}",
    ])


def _selection(chapter, data):
    mode, tone, text = data.get("mode"), data.get("tone", ""), data.get("text")
    start = clean_id(data.get("offset"))
    if (not isinstance(mode, str) or mode not in EDIT_MODES or not isinstance(tone, str)
            or len(tone) > 80 or (mode == "tone" and not tone.strip())
            or not isinstance(text, str) or not text.strip() or len(text) > 3000 or start is None or start < 0):
        raise InvalidInput
    body = chapter.content.replace("\r\n", "\n").replace("\r", "\n")
    end = start + len(text)
    if body[start:end] != text:
        raise Changed
    return json.dumps({
        "任務": EDIT_MODES[mode], "目標語氣": tone if mode == "tone" else "",
        "章名": chapter.title, "前文": body[max(0, start - 500):start],
        "選段": text, "後文": body[end:end + 500],
    }, ensure_ascii=False)


def _parse(raw, purpose, chapter, data):
    try:
        obj = json.loads(strip_code_fence(raw))
        if not isinstance(obj, dict):
            raise ValueError
        if purpose == REVIEW:
            result = {}
            for key in ("issues", "threads"):
                values = obj.get(key)
                if not isinstance(values, list) or len(values) > 10:
                    raise ValueError
                if any(not isinstance(v, str) or not v.strip() or len(v) > 400 for v in values):
                    raise ValueError
                result[key] = list(dict.fromkeys(v.strip() for v in values))
            text = "".join(result["issues"] + result["threads"])
        else:
            text = obj.get("text")
            if (not isinstance(text, str) or not text.strip() or len(text) > 6000
                    or len(chapter.content) + len(text) - len(data["text"]) > MAX_CHAPTER_CONTENT_CHARS):
                raise ValueError
            if text.strip() == data["text"].strip():
                raise ValueError
            result = {"text": text}
        if "\x00" in text:
            raise ValueError
        text.encode("utf-8")
        return result, count_chars(text)
    except (ValueError, TypeError, AttributeError, RecursionError) as exc:
        raise services.LlmError("Invalid story response", text_key="story.invalid_response") from exc


def _serial(book, purpose):
    return book.story_runs.filter(purpose=purpose).values_list("serial", flat=True).first()


def _charge(request, chapter, purpose, serial, model, result, cost):
    # 以短交易做最後檢查。等待模型時程序中斷，不會留下無人結算的預扣。
    with transaction.atomic():
        current = own_chapter(request, chapter.book_id, chapter.pk)
        if (current.content != chapter.content or current.title != chapter.title or current.order != chapter.order
                or current.status == Chapter.Status.GENERATING
                or current.book.genre_id != chapter.book.genre_id or _serial(current.book, purpose) != serial):
            raise Changed
        if not request.user.reserve_credits(cost):
            raise NoCredit
        label = site_text("story.tx_review" if purpose == REVIEW else "story.tx_edit", no=chapter.display_no)
        request.user.settle_credits(cost, cost, label, model.name)
        report = {**result, "chapter_id": chapter.pk, "title": chapter.title, "cost": cost} if purpose == REVIEW else {}
        StoryRun.objects.update_or_create(
            book=current.book, purpose=purpose, defaults={"serial": uuid.uuid4(), "report": report},
        )


def _request(request, chapter, data, purpose):
    if chapter.status == Chapter.Status.GENERATING:
        raise Changed
    model = suggest_model_for(chapter.book)
    if model is None:
        return api_error("no_model", site_text("errors.no_model"), 400)
    config = SiteConfiguration.get()
    if not config.openrouter_api_key:
        return api_error("no_api_key", site_text("errors.no_api_key"), 400)
    review = purpose == REVIEW
    prompt = _review(chapter) if review else _selection(chapter, data)
    messages = [
        {"role": "system", "content": system_prompt(STORY_REVIEW if review else SELECTION_EDIT)},
        {"role": "user", "content": prompt},
    ]
    target = 2400 if review else max(200, len(data["text"]) * 2)
    estimate = model.estimate_cost(target)
    if request.user.credits < estimate:
        raise NoCredit
    serial = _serial(chapter.book, purpose)
    # 報價綁定資料、費率、模型和上一次已付款的操作。重送已用報價不呼叫模型。
    stamp = [request.user.pk, chapter.pk, purpose, str(serial), model.pk, model.openrouter_id,
             model.rate_per_kchars, estimate, messages, chapter.content]
    fingerprint = hashlib.sha256(json.dumps(stamp).encode()).hexdigest()
    if "quote" not in data:
        return JsonResponse({
            "ms_per_char": generation_speeds(request.user, [model]).get(model.pk), "target": target,
            "quote": signing.dumps(fingerprint, salt="story"), "estimate": estimate,
            "model": model.name, "balance": request.user.credits, "input_chars": sum(len(m["content"]) for m in messages),
        })
    try:
        if not isinstance(data["quote"], str) or signing.loads(data["quote"], salt="story", max_age=600) != fingerprint:
            raise Changed
    except signing.BadSignature as exc:
        raise Changed from exc

    release = acquire_generation_slot(request.user.pk, request)
    try:
        record = start_call(
            request=request, actor=request.user, purpose=purpose, model=model,
            target_type="chapter", target_id=chapter.pk, target_repr=f"章節 #{chapter.pk}", estimated_credits=estimate,
        )
        try:
            raw = services.complete_chat(
                model.openrouter_id, messages, config, max_tokens=min(config.llm_max_tokens, 6000),
                response_format=services.JSON_OBJECT_FORMAT, record=record,
            )
            result, chars = _parse(raw, purpose, chapter, data)
            cost = min(estimate, model.cost_for_chars(chars))
            _charge(request, chapter, purpose, serial, model, result, cost)
        except Exception as exc:
            record.failed(exc, charged_credits=0)
            raise
        record.finish(status=AiCallLog.Status.SUCCEEDED, charged_credits=cost)
        return JsonResponse({**result, "cost": cost, "balance": request.user.credits})
    finally:
        release()


@login_required
@never_cache
@require_POST
def assist(request, book_id, chapter_id):
    chapter = own_chapter(request, book_id, chapter_id)
    data = json_body(request)
    try:
        if data.get("action") not in ("review", "edit"):
            raise InvalidInput
        return _request(request, chapter, data, REVIEW if data["action"] == "review" else EDIT)
    except InvalidInput:
        return api_error("invalid_input", site_text("story.invalid_input"), 400)
    except (Changed, Http404):
        return api_error("changed", site_text("story.changed"), 409)
    except NoCredit:
        return api_error("insufficient_credits", site_text("dialog.insufficient_title"), 402, balance=request.user.credits)
    except SlotUnavailable as exc:
        return busy_response(exc)
    except services.LlmError as exc:
        return api_error("model_failure", services.llm_error_message(exc), 502)
