"""移除成就、條件與會員徽章資料表，並清除可授予的權限。"""
from django.db import migrations


def remove_permissions(apps, schema_editor):
    Permission = apps.get_model("auth", "Permission")
    Permission.objects.using(schema_editor.connection.alias).filter(
        content_type__app_label="achievements",
    ).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("achievements", "0002_seed_achievements"),
    ]

    operations = [
        migrations.DeleteModel(name="UserAchievement"),
        migrations.DeleteModel(name="AchievementRule"),
        migrations.DeleteModel(name="Achievement"),
        migrations.RunPython(remove_permissions, migrations.RunPython.noop),
    ]
