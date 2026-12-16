"""作者以原生表單選擇或重新抽選作品封面。"""
from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import OperationalError, transaction
from django.db.models import F
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from audit.services import set_audit_context
from core.db_errors import is_lock_conflict
from core.media import MediaError, process_cover, replace_image
from core.texts import site_text

from .covers import COVER_ARTS, random_cover_key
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


def _handle_upload(request, book):
    """上傳或移除自訂封面；回傳 (訊息, 是否成功)。只改 cover_image，不動 updated_at。"""
    action = request.POST.get("action")
    if action == "remove":
        replace_image(book, "cover_image", None, queryset=Book.objects.filter(pk=book.pk, owner=request.user))
        set_audit_context(request, action="book.cover_upload_removed", target_type="book", target_id=book.pk,
                          target_repr=f"作品 #{book.pk}")
        return site_text("cover.upload_removed"), True
    try:
        content = process_cover(request.FILES.get("cover_image"))
    except MediaError as exc:
        set_audit_context(request, succeeded=False, details={"error_code": exc.code})
        return site_text(f"media.error_{exc.code}"), False
    replace_image(book, "cover_image", content, queryset=Book.objects.filter(pk=book.pk, owner=request.user))
    set_audit_context(request, action="book.cover_uploaded", target_type="book", target_id=book.pk,
                      target_repr=f"作品 #{book.pk}", details={"bytes": content.size})
    return site_text("cover.upload_saved"), True


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def edit_cover(request, book_id):
    book = own_book(request, book_id)
    if request.method == "POST" and request.POST.get("action") in {"upload", "remove"}:
        message, ok = _handle_upload(request, book)
        if ok:
            messages.success(request, message)
            return redirect("books:book_cover", book_id=book.pk)
        form = BookCoverForm(initial={"cover_key": book.cover_key})
        return render(request, "books/cover.html", {
            "book": book, "form": form, "cover_options": COVER_ARTS, "upload_error": message,
        }, status=400)
    form = BookCoverForm(request.POST if request.method == "POST" else None, initial={"cover_key": book.cover_key})
    status = 200
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                # 與工作台、複製相同：先以不改值的 UPDATE 鎖住作品列，再重查權限與最新封面。
                Book.objects.filter(pk=book.pk, owner=request.user).update(sort_order=F("sort_order"))
                book = own_book(request, book_id)
                Book.objects.select_for_update().get(pk=book.pk)
                if form.cleaned_data["action"] == "shuffle":
                    book.default_cover_key = random_cover_key(exclude=book.cover_art.key)
                    book.cover_key = ""
                else:
                    book.cover_key = form.cleaned_data["cover_key"]
                # 不改 updated_at，換圖不會成為章節更新或改變作品排序。
                book.save(update_fields=["cover_key", "default_cover_key"])
                set_audit_context(
                    request, action="book.cover_updated", target_type="book", target_id=book.pk,
                    target_repr=f"作品 #{book.pk}",
                    details={"cover_key": book.cover_art.key, "automatic": not bool(book.cover_key)},
                )
        except OperationalError as exc:
            if not is_lock_conflict(exc):
                raise
            book = own_book(request, book_id)
            form.add_error(None, site_text("cover.busy"))
            status = 409
        else:
            messages.success(request, site_text("cover.saved"))
            return redirect("books:book_cover", book_id=book.pk)
    return render(request, "books/cover.html", {"book": book, "form": form, "cover_options": COVER_ARTS}, status=status)
