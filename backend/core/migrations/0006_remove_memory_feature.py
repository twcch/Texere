"""移除記憶庫功能：刪掉專屬文案與資料表。

記憶庫的內容在移除前已匯出到 data/memory_backup_2026-08-24.json；
稽核紀錄的 memory 分類刻意保留，既有歷史仍顯示得出名稱。
"""
from django.core.cache import cache
from django.db import migrations


MEMORY_TEXT_KEYS = (
    "dialog.chapter_memory_body",
    "dialog.chapter_memory_empty",
    "dialog.character_memory_body",
    "dialog.character_memory_empty",
    "dialog.memory_apply",
    "dialog.memory_body",
    "dialog.memory_empty",
    "dialog.memory_manage",
    "dialog.memory_title",
    "memory.add_detail",
    "memory.applied_chapters",
    "memory.aside_title",
    "memory.chapters_empty",
    "memory.chapters_hint",
    "memory.chapters_title",
    "memory.count_unit",
    "memory.delete",
    "memory.delete_body",
    "memory.delete_confirm",
    "memory.delete_title",
    "memory.deleted",
    "memory.detail_label_ph",
    "memory.detail_value_ph",
    "memory.details_hint",
    "memory.details_title",
    "memory.error_limit",
    "memory.error_title",
    "memory.field_content",
    "memory.field_content_ph",
    "memory.field_status",
    "memory.field_summary",
    "memory.field_summary_ph",
    "memory.field_title",
    "memory.field_title_ph_character",
    "memory.field_title_ph_global",
    "memory.field_title_ph_plot",
    "memory.hint_character",
    "memory.hint_global",
    "memory.hint_plot",
    "memory.kicker",
    "memory.kind_character",
    "memory.kind_global",
    "memory.kind_plot",
    "memory.lede",
    "memory.list_empty",
    "memory.new_entry",
    "memory.new_heading",
    "memory.preview_hint",
    "memory.preview_title",
    "memory.remove_detail",
    "memory.save",
    "memory.saved",
    "memory.status_off",
    "memory.status_off_tag",
    "memory.status_on",
    "memory.suggest_bad_kind",
    "memory.suggest_btn",
    "memory.suggest_btn_free",
    "memory.suggest_empty",
    "memory.suggest_hint",
    "memory.suggest_note",
    "memory.suggest_note_free",
    "memory.title",
    "nav.memory",
    "studio.chapter_memory_applied_note",
    "studio.character_memory_applied",
    "studio.memory_applied_note",
    "studio.memory_link",
    "tx.memory_suggest",
)

# 依外鍵相依順序丟棄；memory app 已從程式碼移除，這裡直接下 SQL。
MEMORY_TABLES = (
    "memory_memoryentry_books",
    "memory_memoryentry_chapters",
    "memory_memorydetail",
    "memory_memoryentry",
    "memory_memorypresetoption",
)


def remove_memory_texts(apps, schema_editor):
    """刪掉記憶庫專屬的那批文案（不可逆，見 Migration.operations）。"""
    SiteText = apps.get_model("core", "SiteText")
    SiteText.objects.filter(key__in=MEMORY_TEXT_KEYS).delete()
    cache.delete("core.site_texts")


def drop_memory_tables(apps, schema_editor):
    """丟掉記憶庫的資料表、遷移紀錄、權限與 content type。

    memory app 已經從程式碼移除，沒有 model 可以給 Django 產生刪除操作，
    所以直接下 SQL；依外鍵相依順序丟，存在才丟。
    """
    connection = schema_editor.connection
    existing = set(connection.introspection.table_names())
    with connection.cursor() as cursor:
        for table in MEMORY_TABLES:
            if table in existing:
                cursor.execute(f"DROP TABLE {connection.ops.quote_name(table)}")
        # app 已不存在，留著遷移紀錄只會讓 showmigrations 出現孤兒項目
        cursor.execute("DELETE FROM django_migrations WHERE app = 'memory'")

    Permission = apps.get_model("auth", "Permission")
    ContentType = apps.get_model("contenttypes", "ContentType")
    Permission.objects.filter(content_type__app_label="memory").delete()
    ContentType.objects.filter(app_label="memory").delete()


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0005_support_pack_payment_texts"),
        ("auth", "0012_alter_user_first_name_max_length"),
        ("contenttypes", "0002_remove_content_type_name"),
    ]

    operations = [
        # 兩者都不可逆：文案由 defaults.py 補、資料表要從備份 JSON 還原
        migrations.RunPython(remove_memory_texts, migrations.RunPython.noop),
        migrations.RunPython(drop_memory_tables, migrations.RunPython.noop),
    ]
