"""以 Django 的 default_site 擴充後台，保留自動註冊與 admin namespace。"""
from django.contrib.admin.apps import AdminConfig


class TexereAdminConfig(AdminConfig):
    default_site = "core.admin_site.TexereAdminSite"
