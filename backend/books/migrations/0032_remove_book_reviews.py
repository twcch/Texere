"""移除作品書評：刪除書評、作者回覆、檢舉、送出收據與收件匣回執，移除「互動」來源偏好與可授予的權限。

收件匣只剩作品更新，更新的查閱時間另存在 BookUpdateSeen，回執資料表只服務過互動來源，因此一併退役。
保留內容類型，既有的 Django 後台稽核紀錄（LogEntry）才不會被連帶刪除；活動紀錄同樣保留。
"""
from django.db import migrations

REVIEW_MODELS = ("bookreview", "bookreviewreply", "bookreviewreport", "bookreviewsubmission", "inboxreceipt")


def remove_permissions(apps, schema_editor):
    Permission = apps.get_model("auth", "Permission")
    Permission.objects.using(schema_editor.connection.alias).filter(
        content_type__app_label="books", content_type__model__in=REVIEW_MODELS,
    ).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("books", "0031_remove_chapter_comments"),
    ]

    # 先刪引用書評的資料表，再刪書評。
    operations = [
        migrations.DeleteModel(name="BookReviewReport"),
        migrations.DeleteModel(name="BookReviewReply"),
        migrations.DeleteModel(name="BookReviewSubmission"),
        migrations.DeleteModel(name="BookReview"),
        migrations.DeleteModel(name="InboxReceipt"),
        migrations.RemoveField(model_name="inboxpreference", name="replies"),
        migrations.RunPython(remove_permissions, migrations.RunPython.noop),
    ]
