"""贊助禮包編號改由發號器配發，刪掉禮包也不會把號碼還回去重用。

建立發號器時對齊既有禮包的最高號，之後新增的禮包才會接著往下編。
"""
from django.db import migrations, models


def align_with_existing_codes(apps, schema_editor):
    """把發號器對齊既有禮包的最高號，新禮包才會接著往下編。

    編號零填充成固定寬度，所以字串取最大等同數字取最大。
    """
    SupportPack = apps.get_model("accounts", "SupportPack")
    SupportPackCodeSequence = apps.get_model("accounts", "SupportPackCodeSequence")

    # 編號零填充成固定寬度，字串取最大等同數字取最大
    latest = SupportPack.objects.order_by("-code").values_list("code", flat=True).first()
    last_serial = int(latest.removeprefix("SP-")) if latest else 0
    SupportPackCodeSequence.objects.update_or_create(
        pk=1, defaults={"last_serial": last_serial},
    )


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0006_supportpack_code"),
    ]

    operations = [
        migrations.CreateModel(
            name="SupportPackCodeSequence",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("last_serial", models.PositiveIntegerField(default=0, verbose_name="最後配發的序號")),
            ],
            options={
                "verbose_name": "贊助禮包編號發號器",
                "verbose_name_plural": "贊助禮包編號發號器",
            },
        ),
        migrations.RunPython(align_with_existing_codes, migrations.RunPython.noop),
    ]
