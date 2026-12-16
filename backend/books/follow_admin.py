"""追蹤及查閱紀錄僅供後台巡檢，會員操作由正式 POST 入口管理。"""
from django.contrib import admin

from .follow_models import AuthorFollow, BookUpdateSeen
from .models import Book


class _ReadOnlyFollowAdmin(admin.ModelAdmin):
    actions = None

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(AuthorFollow)
class AuthorFollowAdmin(_ReadOnlyFollowAdmin):
    list_display = ("user", "author", "created_at")
    list_select_related = ("user", "author")
    search_fields = ("user__username", "author__username", "author__pen_name")
    readonly_fields = ("user", "author", "created_at")
    ordering = ("-created_at", "-pk")


@admin.register(BookUpdateSeen)
class BookUpdateSeenAdmin(_ReadOnlyFollowAdmin):
    list_display = ("user", "book", "checked_at")
    list_select_related = ("user", "book")
    search_fields = ("user__username", "book__title")
    readonly_fields = ("user", "book", "checked_at")
    ordering = ("-checked_at", "-pk")

    def get_queryset(self, request):
        return super().get_queryset(request).filter(book__in=Book.objects.for_age(request.user))
