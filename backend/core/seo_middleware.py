"""HTML、API、下載與後台都遵守同一索引政策，錯誤狀態不被改寫。"""
from .seo import INDEX_ROBOTS, NOINDEX_ROBOTS


class SearchIndexingMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if response.status_code == 200 and getattr(request, "seo_indexable", False):
            robots = INDEX_ROBOTS
        elif getattr(request, "_seo_context", {}).get("public", False):
            robots = NOINDEX_ROBOTS
        else:
            robots = "noindex, nofollow"
        response.headers.setdefault("X-Robots-Tag", robots)
        return response
