"""清除已移除的作品排行榜文案，以及已沒有表單使用的兩則編輯文案。

排行榜依收藏即時計算，沒有專屬資料表或欄位，資料庫只需要刪掉這些文案。被刪的包括排行榜頁、
書櫃的「收藏排行」排序、作品卡收藏數，以及只有已退役的留言與書評表單用過的送出識別碼換發與衝突連結。
這些文案已沒有頁面會顯示，後台自訂過的也一併刪除；其他文案不動。
"""
from django.core.cache import cache
from django.db import migrations

REMOVED_KEYS = (
    "catalog.popular",
    "catalog.rankings_title",
    "catalog.rankings_note",
    "catalog.rankings_period_note",
    "catalog.period",
    "catalog.period_all",
    "catalog.period_week",
    "catalog.period_month",
    "catalog.bookmark_count",
    "catalog.rankings_empty",
    "editing.request_key_renewed",
    "editing.conflict_existing_link",
)


def remove_texts(apps, schema_editor):
    manager = apps.get_model("core", "SiteText").objects.using(schema_editor.connection.alias)
    manager.filter(key__in=REMOVED_KEYS).delete()
    cache.delete("core.site_texts")


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0080_remove_book_review_texts"),
    ]
    operations = [migrations.RunPython(remove_texts, migrations.RunPython.noop)]
