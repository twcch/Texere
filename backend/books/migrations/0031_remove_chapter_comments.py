"""移除章節留言：刪除留言與檢舉資料表、收件匣的留言已讀回執與可授予的權限。

保留內容類型，既有的 Django 後台稽核紀錄（LogEntry）才不會被連帶刪除；活動紀錄同樣保留。
"""
from django.db import migrations

COMMENT_MODELS = ("chaptercomment", "chaptercommentreport")


def remove_receipts(apps, schema_editor):
    apps.get_model("books", "InboxReceipt").objects.using(schema_editor.connection.alias).filter(
        kind="comments",
    ).delete()


def remove_permissions(apps, schema_editor):
    Permission = apps.get_model("auth", "Permission")
    Permission.objects.using(schema_editor.connection.alias).filter(
        content_type__app_label="books", content_type__model__in=COMMENT_MODELS,
    ).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("books", "0030_style_samples"),
    ]

    # 先刪引用者（檢舉），再刪被引用的資料表。
    operations = [
        migrations.RunPython(remove_receipts, migrations.RunPython.noop),
        migrations.DeleteModel(name="ChapterCommentReport"),
        migrations.DeleteModel(name="ChapterComment"),
        migrations.RunPython(remove_permissions, migrations.RunPython.noop),
    ]
