"""移除付費章節與作品經營：刪除章節購買紀錄、每章售價與收費標記、閱讀統計資料表，以及可授予的權限。

所有已發布章節改為完整公開。保留內容類型，既有的 Django 後台稽核紀錄（LogEntry）才不會被連帶刪除；
活動紀錄同樣保留。
"""
from django.db import migrations

REMOVED_MODELS = ("chapterpurchase", "chapterreaddaily", "chapterreadvisit")


def remove_permissions(apps, schema_editor):
    Permission = apps.get_model("auth", "Permission")
    Permission.objects.using(schema_editor.connection.alias).filter(
        content_type__app_label="books", content_type__model__in=REMOVED_MODELS,
    ).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("books", "0032_remove_book_reviews"),
    ]

    operations = [
        migrations.DeleteModel(name="ChapterPurchase"),
        migrations.DeleteModel(name="ChapterReadVisit"),
        migrations.DeleteModel(name="ChapterReadDaily"),
        migrations.RemoveConstraint(model_name="book", name="book_chapter_price_multiple_ten"),
        migrations.RemoveField(model_name="book", name="chapter_price_coins"),
        migrations.RemoveField(model_name="chapter", name="is_paid"),
        migrations.RunPython(remove_permissions, migrations.RunPython.noop),
    ]
