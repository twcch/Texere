"""移除已退役社群的收件匣偏好與收據。"""
from django.db import migrations


def remove_receipts(apps, schema_editor):
    apps.get_model("books", "InboxReceipt").objects.using(schema_editor.connection.alias).filter(
        kind="community",
    ).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("books", "0028_book_cover_image"),
        ("community", "0004_remove_community"),
    ]
    operations = [
        migrations.RemoveField(model_name="inboxpreference", name="community"),
        migrations.RunPython(remove_receipts, migrations.RunPython.noop),
    ]
