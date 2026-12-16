"""贊助禮包改用流水編號當身分，名稱不再要求唯一。

禮包賣出後就不能刪，名稱又可能在不同檔期重複（例如每年的「限時回饋禮包」），
所以身分改由建立時配發、之後永不變動的 SP-000001 流水編號承擔。
既有禮包依建立順序（pk）補號。
"""
from django.db import migrations, models


def assign_codes(apps, schema_editor):
    """替既有禮包補上流水編號，依建立順序（pk）從 SP-000001 編起。"""
    SupportPack = apps.get_model("accounts", "SupportPack")
    for serial, pack in enumerate(SupportPack.objects.order_by("pk"), start=1):
        SupportPack.objects.filter(pk=pack.pk).update(code=f"SP-{serial:06d}")


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0005_support_packs"),
    ]

    operations = [
        # 先以空值加欄位，回填完才上唯一約束，既有資料才不會在中途撞號
        migrations.AddField(
            model_name="supportpack",
            name="code",
            field=models.CharField(
                default="", editable=False, max_length=20, verbose_name="禮包編號",
            ),
            preserve_default=False,
        ),
        migrations.RunPython(assign_codes, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="supportpack",
            name="code",
            field=models.CharField(
                editable=False, max_length=20, unique=True, verbose_name="禮包編號",
            ),
        ),
        migrations.AlterField(
            model_name="supportpack",
            name="name",
            field=models.CharField(max_length=60, verbose_name="禮包名稱"),
        ),
    ]
