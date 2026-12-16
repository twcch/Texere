"""會員頭像的上傳與移除；檔案由 core.media 驗證並重新編碼。"""
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from audit.services import set_audit_context
from core.media import MediaError, process_avatar, replace_image
from core.texts import site_text


@login_required
@require_POST
def avatar(request):
    User = get_user_model()
    user = request.user
    if request.POST.get("action") == "remove":
        replace_image(user, "avatar", None, queryset=User.objects.filter(pk=user.pk, is_active=True))
        set_audit_context(request, action="account.avatar_removed", target_type="user", target_id=user.pk,
                          target_repr=f"會員 #{user.pk}")
        messages.success(request, site_text("account.avatar_removed"))
        return redirect("accounts:account")
    try:
        content = process_avatar(request.FILES.get("avatar"))
    except MediaError as exc:
        set_audit_context(request, succeeded=False, details={"error_code": exc.code})
        return render(request, "accounts/avatar_error.html", {"message": site_text(f"media.error_{exc.code}")}, status=400)
    replace_image(user, "avatar", content, queryset=User.objects.filter(pk=user.pk, is_active=True))
    set_audit_context(request, action="account.avatar_uploaded", target_type="user", target_id=user.pk,
                      target_repr=f"會員 #{user.pk}", details={"bytes": content.size})
    messages.success(request, site_text("account.avatar_saved"))
    return redirect("accounts:account")
