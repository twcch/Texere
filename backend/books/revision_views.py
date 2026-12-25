"""只供作者工作台的版本 API。所有入口沿用作品擁有者與年齡檢查。"""
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from audit.services import set_audit_context
from core.api import api_error, json_body
from core.texts import site_text

from .endpoints.common import _busy
from .revision_models import ChapterRevision
from .revisions import (
    MAX_REVISIONS,
    RevisionBusy,
    RevisionConflict,
    RevisionStorageError,
    chapter_version_token,
    restore_revision,
)
from .utils import own_chapter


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
    chapter = own_chapter(request, book_id, chapter_id)
    return JsonResponse({
        "current_version": chapter_version_token(chapter),
        "revisions": [_metadata(revision) for revision in chapter.revisions.defer("content")[:MAX_REVISIONS]],
    })


@login_required
@require_GET
@never_cache
def chapter_revision(request, book_id, chapter_id, revision_id):
    chapter = own_chapter(request, book_id, chapter_id)
    revision = get_object_or_404(ChapterRevision, pk=revision_id, chapter_id=chapter.pk)
    return JsonResponse({
        "current_version": chapter_version_token(chapter),
        "revision": {**_metadata(revision), "content": revision.content},
    })


@login_required
@require_POST
@never_cache
def chapter_revision_restore(request, book_id, chapter_id, revision_id):
    chapter = own_chapter(request, book_id, chapter_id)
    expected = json_body(request).get("expected_version")
    if not isinstance(expected, str) or len(expected) != 64:
        return api_error("revision_conflict", site_text("revision.conflict"), 400)
    try:
        chapter = restore_revision(chapter.pk, revision_id, expected)
    except RevisionBusy:
        return _busy()
    except RevisionConflict:
        return api_error("revision_conflict", site_text("revision.conflict"), 409)
    except RevisionStorageError:
        return api_error("revision_failed", site_text("revision.failed"), 503)
    set_audit_context(
        request, target_type="chapter", target_id=chapter.pk, target_repr=f"章節 #{chapter.pk}",
        details={"book_id": book_id, "revision_id": revision_id},
    )
    return JsonResponse({
        "id": chapter.pk, "title": chapter.title, "status": chapter.status,
        "word_count": chapter.word_count, "current_version": chapter_version_token(chapter),
    })
