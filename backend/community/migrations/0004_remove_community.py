"""移除社群資料表與可授予的權限；保留既有稽核紀錄的內容類型。"""
from django.db import migrations


def remove_permissions(apps, schema_editor):
    Permission = apps.get_model("auth", "Permission")
    Permission.objects.using(schema_editor.connection.alias).filter(
        content_type__app_label="community",
    ).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("community", "0003_admin_field_labels"),
        # 舊搜尋遷移仍須先讀取歷史 Topic，才能建立全新的資料庫。
        ("books", "0027_search_index"),
    ]

    # 先刪引用者，再刪被引用的資料表。
    operations = [
        migrations.DeleteModel(name="Notification"),
        migrations.DeleteModel(name="Report"),
        migrations.DeleteModel(name="SubmissionReceipt"),
        migrations.DeleteModel(name="TopicLike"),
        migrations.DeleteModel(name="TopicSubscription"),
        migrations.DeleteModel(name="Reply"),
        migrations.DeleteModel(name="Topic"),
        migrations.DeleteModel(name="Board"),
        migrations.DeleteModel(name="CommunityConfiguration"),
        migrations.RunPython(remove_permissions, migrations.RunPython.noop),
    ]
