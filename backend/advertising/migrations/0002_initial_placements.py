from django.db import migrations


SLOTS = (
    ("home_banner", "首頁橫幅"),
    ("home_sidebar", "首頁側欄"),
    ("home_feed", "首頁作品列表之間"),
    ("shelf_banner", "作品探索橫幅"),
    ("shelf_footer", "作品探索列表底部"),
    ("reader_sidebar", "閱讀頁側欄"),
    ("reader_end", "閱讀章節結尾"),
    ("community_banner", "社群首頁橫幅"),
    ("community_topic", "社群主題內容之後"),
    ("community_footer", "社群列表底部"),
)


def seed(apps, schema_editor):
    database = schema_editor.connection.alias
    config = apps.get_model("advertising", "AdSenseConfiguration")
    config.objects.using(database).get_or_create(pk=1, defaults={"enabled": False, "site_code": "", "publisher_id": ""})
    placement = apps.get_model("advertising", "AdPlacement")
    for slot, name in SLOTS:
        placement.objects.using(database).get_or_create(slot=slot, defaults={
            "name": name, "enabled": False, "show_desktop": True, "show_mobile": True, "code": "",
        })


class Migration(migrations.Migration):
    dependencies = [("advertising", "0001_initial")]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
