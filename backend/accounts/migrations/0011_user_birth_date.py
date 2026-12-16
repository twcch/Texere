"""新增生日；只補上已確認的 admin 日期，其餘舊會員自行補填。"""

from datetime import date

from django.db import migrations, models

import accounts.validators


def backfill_admin_birth_date(apps, schema_editor):
    users = apps.get_model("accounts", "User").objects.using(schema_editor.connection.alias)
    users.filter(username="admin", birth_date__isnull=True).update(birth_date=date(1993, 12, 18))


class Migration(migrations.Migration):
    dependencies = [("accounts", "0010_coin_wallet")]

    operations = [
        migrations.AddField(
            model_name="user",
            name="birth_date",
            field=models.DateField(
                null=True, validators=[accounts.validators.validate_birth_date], verbose_name="生日",
            ),
        ),
        migrations.RunPython(backfill_admin_birth_date, migrations.RunPython.noop),
    ]
