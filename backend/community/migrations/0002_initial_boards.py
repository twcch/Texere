from django.db import migrations


def seed(apps, schema_editor):
    database = schema_editor.connection.alias
    apps.get_model("community", "CommunityConfiguration").objects.using(database).get_or_create(pk=1)
    board = apps.get_model("community", "Board")
    for slug, name, description, order, moderators_only in (
        ("writing", "創作交流", "分享寫作方法、靈感與創作過程，和其他作者交流。", 10, False),
        ("stories", "作品討論", "交流閱讀心得與作品推薦；討論劇情時請先標示雷點。", 20, False),
        ("announcements", "站務公告", "平台公告與使用說明，由版主發布主題。", 30, True),
    ):
        board.objects.using(database).get_or_create(slug=slug, defaults={
            "name": name, "description": description, "sort_order": order,
            "moderators_only": moderators_only, "rules": "尊重他人，避免洗版與公開個人資料。內容請遵守版區主題。",
        })


class Migration(migrations.Migration):
    dependencies = [("community", "0001_initial")]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
