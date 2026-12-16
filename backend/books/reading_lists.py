"""原生書單頁面；所有寫入只接受會員本人、POST 及 CSRF。"""
from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Exists, F, OuterRef, Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from core.api import clean_id
from core.form_fields import PlainTextField
from core.texts import site_text

from .age_access import enforce_book_access
from .list_models import ReadingList, ReadingListItem
from .models import Book, Chapter


class ReadingListForm(forms.ModelForm):
    # 說明是長文：先統一換行再驗證，不輸出 maxlength，貼上超長內容時保留原稿並由計數提示。
    description = PlainTextField(max_length=500, required=False, widget=forms.Textarea(attrs={"class": "input", "rows": 3}))

    class Meta:
        model = ReadingList
        fields = ("title", "description", "is_public")
        widgets = {
            "title": forms.TextInput(attrs={"class": "input", "maxlength": 80}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field, key in (("title", "lists.name"), ("description", "lists.description"), ("is_public", "lists.public")):
            self.fields[field].label = site_text(key)
        self.fields["title"].error_messages["required"] = site_text("lists.required")
        for field, limit in (("title", 80), ("description", 500)):
            self.fields[field].error_messages["max_length"] = site_text("lists.max_length", n=limit)


def _books(user, *, own=False):
    query = Book.objects.for_age(user).filter(owner__is_active=True)
    query = query.filter(Q(is_public=True) | Q(owner_id=user.pk)) if own else query.filter(is_public=True)
    return query.annotate(_has_done=Exists(Chapter.objects.published().filter(book_id=OuterRef("pk")))).filter(_has_done=True)


def _own_list(request, list_id, *, lock=False):
    queryset = ReadingList.objects.filter(user=request.user)
    if lock:
        # 先鎖住書單列，重送／同時加入不會略過品項上限。
        if not queryset.filter(pk=list_id).update(updated_at=F("updated_at")):
            raise Http404
        queryset = queryset.select_for_update()
    return get_object_or_404(queryset, pk=list_id)


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def reading_lists(request):
    form = ReadingListForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        reading_list = form.save(commit=False)
        reading_list.user = request.user
        reading_list.save()
        messages.success(request, site_text("lists.saved"))
        return redirect("books:reading_list", list_id=reading_list.pk)
    page = Paginator(ReadingList.objects.filter(user=request.user), 12).get_page(request.GET.get("page"))
    return render(request, "books/reading_lists.html", {
        "list_form": form, "reading_lists": page.object_list, "page_obj": page,
        "page_range": page.paginator.get_elided_page_range(page.number, on_each_side=1, on_ends=1),
    }, status=400 if request.method == "POST" else 200)


@never_cache
@require_GET
def reading_list(request, list_id):
    reading_list = get_object_or_404(ReadingList.objects.select_related("user").only(
        "id", "user_id", "title", "description", "is_public", "user__id", "user__pen_name", "user__username",
    ).filter(user__is_active=True), pk=list_id)
    own = request.user.is_authenticated and reading_list.user_id == request.user.pk
    if not own and not reading_list.is_public:
        raise Http404
    books = _books(request.user, own=own).filter(
        reading_list_items__reading_list=reading_list,
    ).select_related("owner", "genre").only(
        "pk", "title", "blurb", "owner_id", "genre_id", "is_public", "is_finished",
        "created_at", "updated_at",
        "cover_key", "default_cover_key", "cover_image",
        "owner__id", "owner__username", "owner__pen_name",
        "genre__id", "genre__name", "genre__is_age_restricted",
    ).with_published_stats().order_by("-reading_list_items__created_at", "-pk")
    page = Paginator(books, 12).get_page(request.GET.get("page"))
    unavailable_count = max(reading_list.items.count() - page.paginator.count, 0) if own else 0
    # 加入選單僅查本人可見收藏；不把私人作品或不合資格作品放入其他訪客的表單。
    candidates = _books(request.user, own=True).filter(reader_bookmarks__user=request.user).exclude(
        reading_list_items__reading_list=reading_list,
    ).order_by("title", "pk").values("pk", "title")[:100] if own else []
    return render(request, "books/reading_list.html", {
        "reading_list": reading_list, "is_list_owner": own, "list_books": page.object_list,
        "unavailable_count": unavailable_count,
        "list_candidates": candidates, "page_obj": page,
        "page_range": page.paginator.get_elided_page_range(page.number, on_each_side=1, on_ends=1),
    })


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def edit_reading_list(request, list_id):
    reading_list = _own_list(request, list_id)
    # 表單綁定另一個實例：驗證失敗時頁首仍顯示已儲存的書單名稱，不會出現未儲存的字。
    instance = ReadingList.objects.get(pk=reading_list.pk) if request.method == "POST" else reading_list
    form = ReadingListForm(request.POST if request.method == "POST" else None, instance=instance)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, site_text("lists.saved"))
        return redirect("books:reading_list", list_id=list_id)
    return render(request, "books/reading_list_edit.html", {"list_form": form, "reading_list": reading_list},
                  status=400 if request.method == "POST" else 200)


@login_required
@require_POST
@transaction.atomic
def add_list_book(request, list_id):
    reading_list = _own_list(request, list_id, lock=True)
    book_id = clean_id(request.POST.get("book_id"))
    book = get_object_or_404(Book.objects.select_related("genre").filter(
        Q(is_public=True) | Q(owner=request.user), owner__is_active=True,
    ), pk=book_id)
    enforce_book_access(book, request.user)
    if not book.published_chapters().exists():
        raise Http404
    if reading_list.items.filter(book=book).exists():
        return redirect("books:reading_list", list_id=list_id)
    if reading_list.items.count() >= 100:
        messages.error(request, site_text("lists.limit"))
    else:
        ReadingListItem.objects.create(reading_list=reading_list, book=book)
        reading_list.save(update_fields=["updated_at"])
        messages.success(request, site_text("lists.added"))
    return redirect("books:reading_list", list_id=list_id)


@login_required
@require_POST
def remove_list_book(request, list_id, book_id):
    reading_list = _own_list(request, list_id)
    reading_list.items.filter(book_id=book_id).delete()
    messages.success(request, site_text("lists.removed"))
    return redirect("books:reading_list", list_id=list_id)


@login_required
@require_POST
@transaction.atomic
def clean_reading_list(request, list_id):
    reading_list = _own_list(request, list_id, lock=True)
    reading_list.items.exclude(book_id__in=_books(request.user, own=True).values("pk")).delete()
    messages.success(request, site_text("lists.cleaned"))
    return redirect("books:reading_list", list_id=list_id)


@login_required
@require_POST
def delete_reading_list(request, list_id):
    reading_list = _own_list(request, list_id)
    if request.POST.get("confirm") != "1":
        messages.error(request, site_text("lists.confirm_required"))
        return redirect("books:reading_list_edit", list_id=list_id)
    reading_list.delete()
    messages.success(request, site_text("lists.deleted"))
    return redirect("books:reading_lists")
