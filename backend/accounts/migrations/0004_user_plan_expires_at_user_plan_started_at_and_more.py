"""方案的生效與到期時間，外加「預設方案只能有一個」的資料庫約束。

唯一性交給資料庫守門，後台就不可能不小心設出兩個預設方案。
（隨方案制在 0005 一併退場。）
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0003_user_plan_credits_granted_and_more'),
    ]

    operations = [
        migrations.AddField(
            model_name='user',
            name='plan_expires_at',
            field=models.DateTimeField(blank=True, help_text='非預設方案為期 30 天，到期後自動退回預設方案；預設方案留空表示不到期。', null=True, verbose_name='方案到期時間'),
        ),
        migrations.AddField(
            model_name='user',
            name='plan_started_at',
            field=models.DateTimeField(blank=True, help_text='目前這個方案是什麼時候開始的。', null=True, verbose_name='方案生效時間'),
        ),
        migrations.AddConstraint(
            model_name='plan',
            constraint=models.UniqueConstraint(condition=models.Q(('is_default', True)), fields=('is_default',), name='only_one_default_plan'),
        ),
    ]
