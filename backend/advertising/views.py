"""根目錄 ads.txt：使用後台已驗證的 AdSense 發布商 ID。"""
from django.core.exceptions import ValidationError
from django.http import HttpResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from .models import AdSenseConfiguration
from .parser import parse_site_code


@never_cache
@require_safe
def ads_txt(request):
    config = AdSenseConfiguration.get()
    publisher = ""
    if config and config.site_code:
        try:
            publisher = parse_site_code(config.site_code)
        except ValidationError:
            pass
    if not publisher or config.publisher_id != publisher:
        return HttpResponse("", status=404, content_type="text/plain; charset=utf-8")
    # 發布商授權與顯示總開關分開；暫停廣告時仍保留 ads.txt 驗證。
    return HttpResponse(
        f"google.com, {publisher.removeprefix('ca-')}, DIRECT, f08c47fec0942fa0\n",
        content_type="text/plain; charset=utf-8",
    )
