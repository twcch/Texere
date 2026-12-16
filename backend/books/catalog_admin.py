"""標籤字典管理；作品關聯由作者原生表單維護，不開放後台改列。"""
from django.contrib import admin

from .catalog_models import BookTag


@admin.register(BookTag)
class BookTagAdmin(admin.ModelAdmin):
    list_display = ("name",)
    search_fields = ("name",)

    def has_delete_permission(self, request, obj=None):
        return False
