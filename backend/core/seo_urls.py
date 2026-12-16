"""搜尋引擎的根目錄資源；正式路由由 config.urls 接上。"""
from django.urls import path

from . import seo_crawling

app_name = "seo"

urlpatterns = [
    path("robots.txt", seo_crawling.robots_txt, name="robots_txt"),
    path("sitemap.xml", seo_crawling.sitemap_index, name="sitemap_index"),
    path("sitemap-<str:section>.xml", seo_crawling.sitemap_section, name="sitemap_section"),
]
