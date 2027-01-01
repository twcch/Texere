"""畫面路由。公開頁在根目錄下，會員自己的東西一律掛在 /my/ 底下。

    /                        首頁
    /books/                  公開書櫃
    /books/<id>/             閱讀（預設第一章）
    /books/<id>/chapters/<n> 閱讀指定章次
    /support-packs/          贊助禮包與計費
    /plans/                  舊網址，永久轉向 /support-packs/
    /my/books/               我的書櫃（GET 列表、POST 建立）
    /my/books/new/           新增作品的表單
    /my/books/<id>/          工作台（轉往第一章）
    /my/books/<id>/chapters/<id>/  工作台
    /my/support-packs/       購買 credit 禮包（POST；付費禮包前往綠界付款，免費禮包直接領取）
"""
from django.urls import path

from . import (
    catalog,
    cover_views,
    discovery,
    exports,
    following,
    generation_tasks,
    inbox,
    publication,
    reader_library,
    reading_lists,
    recap_views,
    sample_views,
    setting_views,
    story_views,
    views,
)

app_name = "books"

urlpatterns = [
    path("my/books/<int:book_id>/story/", story_views.story_tools, name="story_tools"),
    path("my/discovery/preferences/", discovery.preferences, name="discovery_preferences"),
    path("my/inbox/seen/", inbox.inbox_seen, name="inbox_seen"),
    path("my/tasks/", generation_tasks.generation_tasks, name="generation_tasks"),
    path("my/inbox/", inbox.inbox, name="inbox"),
    path("my/inbox/preferences/", inbox.inbox_preferences, name="inbox_preferences"),
    path("my/inbox/<str:kind>/<int:source_id>/open/", inbox.inbox_open, name="inbox_open"),
    path("my/books/<int:book_id>/setting-history/", setting_views.setting_history, name="setting_history"),
    path("my/books/<int:book_id>/setting-history/<int:change_id>/undo/", setting_views.setting_undo, name="setting_undo"),
    path("my/books/<int:book_id>/recaps/", recap_views.book_recaps, name="book_recaps"),
    path("my/books/<int:book_id>/recaps/auto/", recap_views.set_auto_recap, name="book_recap_auto"),
    path(
        "my/books/<int:book_id>/recaps/<int:chapter_id>/generate/",
        recap_views.generate_chapter_recap, name="book_recap_generate",
    ),
    path("my/books/<int:book_id>/samples/", sample_views.book_samples, name="book_samples"),
    path("my/books/<int:book_id>/samples/add/", sample_views.add_sample, name="sample_add"),
    path("my/books/<int:book_id>/samples/<int:sample_id>/save/", sample_views.save_sample, name="sample_save"),
    path("my/books/<int:book_id>/samples/<int:sample_id>/delete/", sample_views.delete_sample, name="sample_delete"),
    path("", views.home, name="home"),
    path("books/", views.shelf, name="shelf"),
    path("authors/<int:author_id>/", following.author_detail, name="author_detail"),
    path("authors/<int:author_id>/follow/", following.set_author_follow, name="author_follow"),
    path("books/<int:book_id>/", views.reader, name="reader"),
    path("books/<int:book_id>/overview/", publication.book_detail, name="book_detail"),
    path("books/<int:book_id>/bookmark/", reader_library.set_bookmark, name="bookmark"),
    path("books/<int:book_id>/chapters/<int:order>/", views.reader, name="reader_chapter"),
    path("support-packs/", views.support_packs, name="support_packs"),
    path("plans/", views.legacy_plans, name="legacy_plans"),
    path("my/books/", views.my_books, name="my_books"),
    path("my/reading/", reader_library.reading_library, name="reading_library"),
    path("my/following/", following.following_authors, name="following_authors"),
    path("my/updates/", following.book_updates, name="book_updates"),
    path("my/updates/<int:book_id>/seen/", following.mark_update_seen, name="mark_update_seen"),
    path("my/reading-lists/", reading_lists.reading_lists, name="reading_lists"),
    path("reading-lists/<int:list_id>/", reading_lists.reading_list, name="reading_list"),
    path("my/reading-lists/<int:list_id>/edit/", reading_lists.edit_reading_list, name="reading_list_edit"),
    path("my/reading-lists/<int:list_id>/add/", reading_lists.add_list_book, name="reading_list_add"),
    path("my/reading-lists/<int:list_id>/clean/", reading_lists.clean_reading_list, name="reading_list_clean"),
    path("my/reading-lists/<int:list_id>/remove/<int:book_id>/", reading_lists.remove_list_book, name="reading_list_remove"),
    path("my/reading-lists/<int:list_id>/delete/", reading_lists.delete_reading_list, name="reading_list_delete"),
    path("my/books/new/", views.new_book_form, name="new_book"),
    path("my/books/<int:book_id>/", views.studio, name="studio"),
    path("my/books/<int:book_id>/export/", exports.export_book, name="export_book"),
    path("my/books/<int:book_id>/tags/", catalog.edit_tags, name="book_tags"),
    path("my/books/<int:book_id>/cover/", cover_views.edit_cover, name="book_cover"),
    path("my/books/<int:book_id>/chapters/<int:chapter_id>/", views.studio, name="studio_chapter"),
    path("my/support-packs/", views.buy_support_pack, name="buy_support_pack"),
]
