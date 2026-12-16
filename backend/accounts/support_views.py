"""未登入也能申請人工核身；收件回條不透露帳號存在與否。"""
import secrets
import uuid

from django import forms
from django.db import DatabaseError
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from core.form_fields import EditingFormMixin, PlainTextField
from core.texts import site_text

from .support import SupportRequestError, owner_digest, submit_request
from .throttle import request_network


class RecoveryRequestForm(EditingFormMixin, forms.Form):
    account_name = forms.CharField(max_length=150)
    contact_email = forms.EmailField(max_length=254)
    details = PlainTextField(max_length=2000, required=False, strip=False, widget=forms.Textarea(attrs={"rows": 5}))
    request_key = forms.UUIDField(initial=uuid.uuid4, widget=forms.HiddenInput)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in ("account_name", "contact_email", "details"):
            self.fields[name].label = site_text("support." + name)
            self.fields[name].widget.attrs["class"] = "input"
        self.fields["contact_email"].widget.attrs["autocomplete"] = "email"


@never_cache
@sensitive_post_parameters("account_name", "contact_email", "details")
@require_http_methods(["GET", "POST"])
def recovery_request(request):
    if "recovery_request_owner" not in request.session:
        request.session["recovery_request_owner"] = secrets.token_urlsafe(24)
    form = RecoveryRequestForm(request.POST if request.method == "POST" else None)
    status = 200
    if request.method == "POST":
        status = 400
        if form.is_valid():
            try:
                row = submit_request(owner=owner_digest(request.session["recovery_request_owner"]),
                                     network=request_network(request), request=request, **form.cleaned_data)
            except SupportRequestError as error:
                status = error.status
                form.add_error(None, site_text("support." + error.code))
                if error.code == "conflict":
                    form.renew_request_key()
            except DatabaseError:
                status = 503
                form.add_error(None, site_text("support.busy"))
            else:
                request.session["recovery_request_receipt"] = str(row.reference)
                return redirect("accounts:recovery_request")
        elif form["request_key"].errors:
            form.renew_request_key()
    receipt = request.session.get("recovery_request_receipt") if request.method == "GET" else None
    if receipt and request.GET.get("new") == "1":
        request.session.pop("recovery_request_receipt", None)
        receipt = None
    return render(request, "accounts/recovery_request.html", {"form": form, "receipt": receipt}, status=status)
