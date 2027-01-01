"""作者限定的參考範文頁：新增、編修、啟用／停用與刪除。

新增與刪除走原生表單；已存在的範文由 static/js/samples.js 透過 ``sample_detail``（PATCH）自動儲存，
沒有 JavaScript 時仍可用每篇的儲存按鈕送出原生表單。
草稿不寫 localStorage、sessionStorage 或網址，只靠離頁提醒；超長由伺服器回報並保留原稿。
刪除要先經 ``?delete=<id>`` 的確認區再送出，避免一個誤點就弄掉一篇整章長度的範文。
"""
from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.defaultfilters import date as format_date
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from core.api import api_error, json_body
from core.form_fields import EditingFormMixin, PlainTextField
from core.templatetags.sitetext import kcomma
from core.texts import site_text

from .endpoints.common import audit_target
from .models import Book
from .sample_models import StyleSample
from .samples import (
    MAX_SAMPLE_CHARS,
    MAX_SAMPLE_FOCUS_CHARS,
    MAX_SAMPLE_TITLE_CHARS,
    MAX_SAMPLES_PER_BOOK,
    SAMPLE_CONTEXT_LIMIT,
    SampleError,
    create_sample,
    remove_sample,
    sample_version,
    style_sample_stats,
    update_sample,
)
from .utils import own_book

ADD_AUTO_ID = "sample-new-%s"


def _edit_auto_id(sample) -> str:
    """同一頁有多個編輯表單，欄位 id 以範文編號區隔；欄位名稱不加前綴，表單各自送出。"""
    return f"sample-{sample.pk}-%s"


class StyleSampleForm(EditingFormMixin, forms.Form):
    """一篇範文的欄位。內容是長文欄位：不輸出 maxlength，超長由伺服器回報。"""

    title = forms.CharField(
        max_length=MAX_SAMPLE_TITLE_CHARS, required=False, widget=forms.TextInput(attrs={"class": "input"}),
    )
    focus = forms.CharField(
        max_length=MAX_SAMPLE_FOCUS_CHARS, required=False, widget=forms.TextInput(attrs={"class": "input"}),
    )
    content = PlainTextField(
        max_length=MAX_SAMPLE_CHARS, collapse_blank_lines=True, required_key="sample.error_required",
        widget=forms.Textarea(attrs={"rows": 12, "class": "input"}),
    )
    is_active = forms.BooleanField(required=False, initial=True)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["content"].error_messages["max_length"] = site_text(
            "sample.error_too_long", per=f"{MAX_SAMPLE_CHARS:,}",
        )
        for name in ("title", "focus", "content"):
            self.fields[name].widget.attrs["aria-describedby"] = f"{self[name].id_for_label}-help"

    def payload(self) -> dict:
        data = self.cleaned_data
        return {
            "title": data["title"], "focus": data["focus"], "content": data["content"], "is_active": data["is_active"],
        }


def _initial(sample) -> dict:
    return {"title": sample.title, "focus": sample.focus, "content": sample.content, "is_active": sample.is_active}


def _expected_version(data, sample) -> str:
    """舊表單未送版本才用讀取時的快照。明確送出空值或格式錯誤不可取得新版本。"""
    if "expected_version" not in data:
        return sample_version(sample)
    version = data["expected_version"]
    return version if isinstance(version, str) and len(version) == 64 else ""


def _label(sample, index) -> str:
    return sample.title or site_text("sample.untitled", n=index)


def _chars_text(sample) -> str:
    return site_text("sample.chars", n=kcomma(len(sample.content)))


def _updated_text(sample) -> str:
    return format_date(timezone.localtime(sample.updated_at), "Y/m/d H:i")


def _budget_text(book) -> str:
    """頁面上方的額度摘要；整頁與自動儲存回應共用，畫面和伺服器算出的數字一致。"""
    stats = style_sample_stats(book)
    return site_text(
        "sample.budget", count=stats["count"], chars=kcomma(stats["chars"]), max_count=MAX_SAMPLES_PER_BOOK,
        max_chars=f"{SAMPLE_CONTEXT_LIMIT:,}", per=f"{MAX_SAMPLE_CHARS:,}",
    )


def _row(sample, index, form=None) -> dict:
    """一篇範文的卡片。form 是驗證沒過、要原樣帶回畫面的那一份；沒有就以目前存的內容起一份。"""
    form = form or StyleSampleForm(initial=_initial(sample), auto_id=_edit_auto_id(sample))
    return {
        "sample": sample,
        "form": form,
        # 驗證失敗或衝突時欄位仍是作者的舊草稿，不可擅自換成伺服器的新版本。
        "version": _expected_version(form.data, sample),
        "chars_text": _chars_text(sample),
        "updated": _updated_text(sample),
        "label": _label(sample, index),
        "errors_id": f"sample-{sample.pk}-errors",
    }


def _render(request, book, *, add_form=None, edit_forms=None, confirm=None, status=200):
    """整頁重繪：新增表單、每篇範文一個編輯表單，以及可選的刪除確認區。"""
    edit_forms = edit_forms or {}
    rows, confirm_row = [], None
    for index, sample in enumerate(book.style_samples.all(), start=1):
        row = _row(sample, index, edit_forms.get(sample.pk))
        rows.append(row)
        if confirm is not None and sample.pk == confirm.pk:
            confirm_row = row
    return render(request, "books/samples.html", {
        "book": book,
        "budget": _budget_text(book),
        "add_form": add_form or StyleSampleForm(auto_id=ADD_AUTO_ID),
        "add_errors_id": "sample-new-errors",
        "rows": rows,
        "confirm": confirm_row,
    }, status=status)


def _redirect(book, sample=None):
    url = reverse("books:book_samples", args=[book.pk])
    return redirect(f"{url}#sample-{sample.pk}" if sample is not None else url)


def _audit(request, book, action, sample):
    """稽核只記編號、長度與啟用狀態，不把範文文字寫進活動明細。"""
    audit_target(
        request, "book", book.pk, action=action,
        details={
            "sample_id": sample.pk,
            "chars": len(sample.content),
            "is_active": sample.is_active,
        },
    )


@login_required
@never_cache
@require_GET
def book_samples(request, book_id):
    book = own_book(request, book_id)
    raw = request.GET.get("delete", "")
    confirm = book.style_samples.filter(pk=int(raw)).first() if raw.isdecimal() and len(raw) < 19 else None
    return _render(request, book, confirm=confirm)


@login_required
@require_POST
def add_sample(request, book_id):
    book = own_book(request, book_id)
    form = StyleSampleForm(request.POST, auto_id=ADD_AUTO_ID)
    if not form.is_valid():
        return _render(request, book, add_form=form)
    try:
        sample, created = create_sample(book, **form.payload())
    except SampleError as exc:
        form.add_error(None, exc.message())
        return _render(request, book, add_form=form, status=exc.status)
    except Book.DoesNotExist:
        # 查到作品之後、寫入之前，整本書被另一個分頁刪掉了。
        raise Http404
    if not created:
        messages.info(request, site_text("sample.duplicate_existing"))
        return _redirect(book, sample)
    _audit(request, book, "book.style_sample_added", sample)
    messages.success(request, site_text("sample.added"))
    return _redirect(book, sample)


@login_required
@require_POST
def save_sample(request, book_id, sample_id):
    book = own_book(request, book_id)
    sample = get_object_or_404(book.style_samples, pk=sample_id)
    form = StyleSampleForm(request.POST, auto_id=_edit_auto_id(sample))
    if not form.is_valid():
        return _render(request, book, edit_forms={sample.pk: form})
    try:
        sample = update_sample(
            book, sample, expected_version=_expected_version(request.POST, sample), **form.payload(),
        )
    except SampleError as exc:
        form.add_error(None, exc.message())
        return _render(request, book, edit_forms={sample.pk: form}, status=exc.status)
    except (StyleSample.DoesNotExist, Book.DoesNotExist):
        raise Http404
    _audit(request, book, "book.style_sample_updated", sample)
    messages.success(request, site_text("sample.saved"))
    return _redirect(book, sample)


@login_required
@require_POST
def delete_sample(request, book_id, sample_id):
    book = own_book(request, book_id)
    sample = get_object_or_404(book.style_samples, pk=sample_id)
    try:
        remove_sample(book, sample)
    except SampleError as exc:
        messages.error(request, exc.message())
        return _redirect(book, sample)
    except Book.DoesNotExist:
        raise Http404
    _audit(request, book, "book.style_sample_deleted", sample)
    messages.success(request, site_text("sample.deleted"))
    return _redirect(book)


def _merged_fields(sample, body: dict) -> dict:
    """自動儲存只送有改的欄位；沒送或型別不對的沿用原值，整份再交給表單驗證。"""
    data = _initial(sample)
    for name in ("title", "focus", "content"):
        if isinstance(body.get(name), str):
            data[name] = body[name]
    if isinstance(body.get("is_active"), bool):
        data["is_active"] = body["is_active"]
    return data


def _invalid(form):
    """表單驗證沒過：第一則錯誤當作訊息，完整的錯誤依欄位附在 fields。"""
    errors = {name: [str(error) for error in found] for name, found in form.errors.items()}
    return api_error("invalid", next(iter(errors.values()))[0], 400, fields=errors)


def _card_json(book, sample) -> dict:
    position = book.style_samples.filter(pk__lte=sample.pk).count()
    return {
        "id": sample.pk,
        "version": sample_version(sample),
        "label": _label(sample, position),
        "chars": _chars_text(sample),
        "is_active": sample.is_active,
        "updated_at": _updated_text(sample),
        "budget": _budget_text(book),
    }


@login_required
@require_http_methods(["PATCH"])
def sample_detail(request, book_id, sample_id):
    """PATCH：自動儲存一篇範文。沒送的欄位維持原值，驗證與寫入規則和儲存表單相同。

    成功時回傳卡片要更新的標題、字數、時間與額度摘要；失敗回 error.message，畫面保留作者的原稿。
    """
    book = own_book(request, book_id)
    sample = get_object_or_404(book.style_samples, pk=sample_id)
    data = json_body(request)
    form = StyleSampleForm(_merged_fields(sample, data))
    if not form.is_valid():
        return _invalid(form)
    try:
        sample = update_sample(
            book, sample, expected_version=_expected_version(data, sample), **form.payload(),
        )
    except SampleError as exc:
        return api_error(exc.code, exc.message(), exc.status if exc.status >= 400 else 400)
    except (StyleSample.DoesNotExist, Book.DoesNotExist):
        raise Http404
    _audit(request, book, "book.style_sample_updated", sample)
    return JsonResponse(_card_json(book, sample))
