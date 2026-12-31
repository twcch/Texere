"""作者原生設定歷史與撤回表單，不向公開頁面提供快照。"""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import DatabaseError
from django.db.models.fields.json import KT
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from core.texts import site_text

from .endpoints.common import audit_target
from .experience_models import SettingChange
from .setting_history import (
    SettingConflict,
    diff_rows,
    fingerprint,
    resource_for,
    state_for_change,
    undo_blocked,
    undo_change,
)
from .utils import own_book

PAGE_SIZE = 50


def _selected_change(request, book):
    """網址上 ?change= 指定要看的那一筆；沒指定或不是編號就不開預覽。"""
    selected = request.GET.get("change", "")
    if not (selected.isdecimal() and len(selected) < 19):
        return None
    return get_object_or_404(SettingChange, pk=int(selected), book=book)


def _preview(change) -> dict:
    """單筆紀錄的前後對照，以及現在還能不能撤回；token 綁住作者此刻看到的現況。"""
    resource = resource_for(change)
    state = state_for_change(change, resource) if resource else None
    return {
        "change": change,
        "diff": diff_rows(change),
        "token": fingerprint(state) if state else "",
        "can_undo": not undo_blocked(change, resource) and state == change.after,
    }


def _list_entry(row) -> dict:
    return {
        "row": row,
        "label": site_text("settings.scope_" + row.scope),
        "name": row.entry_name or row.entry_title or "",
    }


@login_required
@never_cache
@require_GET
def setting_history(request, book_id):
    book = own_book(request, book_id)
    current = _selected_change(request, book)
    preview = _preview(current) if current is not None else None
    # 清單只顯示名稱；前後快照含整段設定與註記，留在資料庫，點進單筆才載入。
    rows = book.setting_changes.defer("before", "after").annotate(
        entry_name=KT("after__fields__name"), entry_title=KT("after__fields__title"),
    )
    page = Paginator(rows, PAGE_SIZE).get_page(request.GET.get("page"))
    return render(request, "books/setting_history.html", {
        "book": book,
        "changes": [_list_entry(row) for row in page],
        "preview": preview,
        "page_obj": page,
    })


@login_required
@never_cache
@require_POST
def setting_undo(request, book_id, change_id):
    book = own_book(request, book_id)
    get_object_or_404(SettingChange, pk=change_id, book=book)
    expected = request.POST.get("expected_version", "")
    try:
        if len(expected) != 64:
            raise SettingConflict
        undo_change(change_id, request.user, expected)
    except SettingChange.DoesNotExist:
        raise Http404
    except (SettingConflict, DatabaseError):
        messages.error(request, site_text("settings.conflict"))
    else:
        audit_target(
            request, "book", book.pk,
            details={"setting_change_id": change_id, "charged_credits_change": 0},
        )
        messages.success(request, site_text("settings.restored"))
    return redirect("books:setting_history", book_id=book.pk)
