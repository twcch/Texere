"""新會員的一次性基礎 credits 搬進全站設定，交給營運端自己調。

只在建立帳號時發一次；日後改這個數字不會回頭刷新既有會員的餘額。
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0002_update_newbook_lede"),
    ]

    operations = [
        migrations.AddField(
            model_name="siteconfiguration",
            name="registration_credits",
            field=models.PositiveIntegerField(
                default=300,
                help_text="建立一般會員帳號時只發放一次；日後修改只影響新帳號，不會刷新既有會員餘額。",
                verbose_name="新會員一次性基礎 credits",
            ),
        ),
    ]
