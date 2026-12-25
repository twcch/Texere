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

from audit.services import set_audit_context
from core.texts import site_text

from .experience_models import SettingChange
from .setting_history import (
    SettingConflict,
    changes,
    fingerprint,
    resource_for,
    state_for_change,
    undo_change,
)
from .utils import own_book


@login_required
@never_cache
@require_GET
def setting_history(request, book_id):
    book = own_book(request, book_id)
    selected = request.GET.get("change", "")
    current = get_object_or_404(SettingChange, pk=int(selected), book=book) if selected.isdecimal() and len(selected) < 19 else None
    preview = None
    if current:
        resource = resource_for(current)
        state = state_for_change(current, resource) if resource else None
        preview = {"change": current, "diff": changes(current), "token": fingerprint(state) if state else "",
                   "can_undo": bool(resource and not current.undone_at and state == current.after
                                    and not (current.scope in {"chapter", "notes"} and resource.status == "generating"))}
    # 清單只顯示名稱；前後快照含整段設定與註記，留在資料庫，點進單筆才載入。
    rows = book.setting_changes.defer("before", "after").annotate(
        entry_name=KT("after__fields__name"), entry_title=KT("after__fields__title"),
    )
    page = Paginator(rows, 50).get_page(request.GET.get("page"))
    return render(request, "books/setting_history.html", {"book": book, "changes": [{"row": row, "label": site_text("settings.scope_" + row.scope), "name": row.entry_name or row.entry_title or ""} for row in page], "preview": preview, "page_obj": page})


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
        set_audit_context(request, target_type="book", target_id=book.pk,
                          details={"setting_change_id": change_id, "charged_credits_change": 0})
        messages.success(request, site_text("settings.restored"))
    return redirect("books:setting_history", book_id=book.pk)
