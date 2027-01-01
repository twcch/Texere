"""只供作者工作台的版本 API。所有入口沿用作品擁有者與年齡檢查。"""
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from core.api import api_error, json_body
from core.texts import site_text

from .chapter_publication import unpublished_changes_annotation
from .endpoints.common import audit_target, chapter_busy
from .field_versions import field_versions
from .models import Chapter
from .revision_models import ChapterRevision
from .revisions import (
    MAX_REVISIONS,
    RevisionBusy,
    RevisionConflict,
    RevisionStorageError,
    chapter_version_token,
    content_version,
    restore_revision,
)
from .utils import own_chapter

# 版本指紋只用當前文字和章節狀態，授權需保留新舊兩種分級判斷欄位。
_ACCESS_FIELDS = ("book__genre__name", "book__genre__is_age_restricted")
_VERSION_FIELDS = (*_ACCESS_FIELDS, "updated_at", "title", "content", "status", "word_count", "model_used_id")


def _version_chapter(request, book_id, chapter_id):
    return own_chapter(request, book_id, chapter_id, queryset=Chapter.objects.only(*_VERSION_FIELDS))


@login_required
@require_GET
@never_cache
def chapter_sync(request, book_id, chapter_id):
    """作者工作台只抓變動的稿件，不把未完成的生成結果或提示送到另一台裝置。"""
    rows = Chapter.objects.select_related("model_used").only(
        *_ACCESS_FIELDS, "title", "content", "word_count", "status", "model_used__name",
        "published_at", "scheduled_publish_at",
    ).annotate(has_unpublished_changes=unpublished_changes_annotation())
    chapter = own_chapter(request, book_id, chapter_id, queryset=rows)
    if chapter.status == Chapter.Status.GENERATING:
        return JsonResponse({"busy": True})
    content = content_version(chapter)
    title = field_versions(chapter, ("title",))["title"]
    if (request.headers.get("X-Content-Version") == content
            and request.headers.get("X-Title-Version") == title):
        return JsonResponse({"unchanged": True})
    return JsonResponse({
        "id": chapter.pk, "title": chapter.title, "title_version": title,
        "content": chapter.content, "content_version": content,
        "word_count": chapter.word_count, "status": chapter.status,
        "model": chapter.model_used.name if chapter.model_used_id else "",
        "published_at": chapter.published_at.isoformat() if chapter.published_at else None,
        "has_unpublished_changes": chapter.has_unpublished_changes,
        "scheduled_publish_at": chapter.scheduled_publish_at.isoformat() if chapter.scheduled_publish_at else None,
    })


def _metadata(revision):
    return {
        "id": revision.pk, "title": revision.title, "status": revision.status,
        "word_count": revision.word_count, "source": revision.source,
        "created_at": revision.created_at.isoformat(),
        "chapter_updated_at": revision.chapter_updated_at.isoformat(),
    }


@login_required
@require_GET
@never_cache
def chapter_revisions(request, book_id, chapter_id):
    chapter = _version_chapter(request, book_id, chapter_id)
    return JsonResponse({
        "current_version": chapter_version_token(chapter),
        "revisions": [_metadata(revision) for revision in chapter.revisions.defer("content")[:MAX_REVISIONS]],
    })


@login_required
@require_GET
@never_cache
def chapter_revision(request, book_id, chapter_id, revision_id):
    chapter = _version_chapter(request, book_id, chapter_id)
    revision = get_object_or_404(ChapterRevision, pk=revision_id, chapter_id=chapter.pk)
    return JsonResponse({
        "current_version": chapter_version_token(chapter),
        "current": {"title": chapter.title, "content": chapter.content},
        "revision": {**_metadata(revision), "content": revision.content},
    })


@login_required
@require_POST
@never_cache
def chapter_revision_restore(request, book_id, chapter_id, revision_id):
    chapter = own_chapter(request, book_id, chapter_id, queryset=Chapter.objects.only(*_ACCESS_FIELDS))
    expected = json_body(request).get("expected_version")
    if not isinstance(expected, str) or len(expected) != 64:
        return api_error("revision_conflict", site_text("revision.conflict"), 400)
    try:
        chapter = restore_revision(chapter.pk, revision_id, expected)
    except RevisionBusy:
        return chapter_busy()
    except RevisionConflict:
        return api_error("revision_conflict", site_text("revision.conflict"), 409)
    except RevisionStorageError:
        return api_error("revision_failed", site_text("revision.failed"), 503)
    audit_target(
        request, "chapter", chapter.pk, details={"book_id": book_id, "revision_id": revision_id},
    )
    return JsonResponse({
        "id": chapter.pk, "title": chapter.title, "status": chapter.status,
        "word_count": chapter.word_count, "current_version": chapter_version_token(chapter),
    })
