"""作者以原生表單選擇或重新抽選作品封面。"""
from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import OperationalError, transaction
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from audit.services import set_audit_context
from core.db_errors import is_lock_conflict
from core.media import MediaError, process_cover, replace_image
from core.texts import site_text

from .covers import COVER_ARTS, random_cover_key
from .endpoints.common import audit_target
from .models import Book
from .utils import own_book


class BookCoverForm(forms.Form):
    cover_key = forms.ChoiceField(required=False)
    action = forms.ChoiceField(choices=[("save", "save"), ("shuffle", "shuffle")])

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["cover_key"].choices = [
            ("", site_text("cover.automatic")),
            *((cover.key, site_text(cover.text_key)) for cover in COVER_ARTS),
        ]
        for field in self.fields.values():
            field.error_messages["invalid_choice"] = site_text("cover.invalid")
            field.error_messages["required"] = site_text("cover.invalid")


def _render(request, book, form, *, status=200, **extra):
    context = {"book": book, "form": form, "cover_options": COVER_ARTS, **extra}
    return render(request, "books/cover.html", context, status=status)


def _back_to_cover(request, book, message):
    messages.success(request, message)
    return redirect("books:book_cover", book_id=book.pk)


def _change_upload(request, book):
    """上傳或移除自訂封面。只改 cover_image，不動 updated_at。"""
    own_row = Book.objects.filter(pk=book.pk, owner=request.user)
    if request.POST.get("action") == "remove":
        replace_image(book, "cover_image", None, queryset=own_row)
        audit_target(request, "book", book.pk, action="book.cover_upload_removed")
        return _back_to_cover(request, book, site_text("cover.upload_removed"))
    try:
        content = process_cover(request.FILES.get("cover_image"))
    except MediaError as exc:
        set_audit_context(request, succeeded=False, details={"error_code": exc.code})
        form = BookCoverForm(initial={"cover_key": book.cover_key})
        message = site_text(f"media.error_{exc.code}")
        return _render(request, book, form, status=400, upload_error=message)
    replace_image(book, "cover_image", content, queryset=own_row)
    audit_target(
        request, "book", book.pk, action="book.cover_uploaded", details={"bytes": content.size},
    )
    return _back_to_cover(request, book, site_text("cover.upload_saved"))


def _apply_choice(request, book_id, form):
    """依表單改用指定的圖庫封面，或重新抽一張預設封面；回傳存好的作品。"""
    with transaction.atomic():
        # 鎖住作品列的同時重查權限與最新封面。
        book = own_book(request, book_id, lock=True)
        if form.cleaned_data["action"] == "shuffle":
            book.default_cover_key = random_cover_key(exclude=book.cover_art.key)
            book.cover_key = ""
        else:
            book.cover_key = form.cleaned_data["cover_key"]
        # 不改 updated_at，換圖不會成為章節更新或改變作品排序。
        book.save(update_fields=["cover_key", "default_cover_key"])
        audit_target(
            request, "book", book.pk, action="book.cover_updated",
            details={"cover_key": book.cover_art.key, "automatic": not bool(book.cover_key)},
        )
    return book


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def edit_cover(request, book_id):
    book = own_book(request, book_id)
    if request.method == "GET":
        return _render(request, book, BookCoverForm(initial={"cover_key": book.cover_key}))
    if request.POST.get("action") in {"upload", "remove"}:
        return _change_upload(request, book)
    form = BookCoverForm(request.POST, initial={"cover_key": book.cover_key})
    if not form.is_valid():
        return _render(request, book, form)
    try:
        book = _apply_choice(request, book_id, form)
    except OperationalError as exc:
        if not is_lock_conflict(exc):
            raise
        book = own_book(request, book_id)
        form.add_error(None, site_text("cover.busy"))
        return _render(request, book, form, status=409)
    return _back_to_cover(request, book, site_text("cover.saved"))
