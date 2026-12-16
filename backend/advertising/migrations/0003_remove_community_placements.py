from django.db import migrations, models


def remove_placements(apps, schema_editor):
    apps.get_model("advertising", "AdPlacement").objects.using(schema_editor.connection.alias).filter(
        slot__in=["community_banner", "community_topic", "community_footer"],
    ).delete()


class Migration(migrations.Migration):
    dependencies = [("advertising", "0002_initial_placements")]
    operations = [
        migrations.RunPython(remove_placements, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="adplacement",
            name="slot",
            field=models.CharField(
                choices=[
                    ("home_banner", "首頁橫幅"), ("home_sidebar", "首頁側欄"),
                    ("home_feed", "首頁作品列表之間"), ("shelf_banner", "作品探索橫幅"),
                    ("shelf_footer", "作品探索列表底部"), ("reader_sidebar", "閱讀頁側欄"),
                    ("reader_end", "閱讀章節結尾"),
                ], editable=False,
                help_text="系統預先建立的版位識別字；不能新增、刪除或改成其他版位。",
                max_length=32, unique=True, verbose_name="固定版位",
            ),
        ),
    ]
