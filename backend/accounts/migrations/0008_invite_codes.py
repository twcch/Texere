"""邀請碼與兌換紀錄：註冊模式設為「限邀請碼」時的入場券。

兌換紀錄另成一張表，才查得出一組邀請碼被誰、在什麼時候用掉。
"""

import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0007_support_pack_code_sequence'),
    ]

    operations = [
        migrations.CreateModel(
            name='InviteCode',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('code', models.CharField(editable=False, max_length=20, unique=True, verbose_name='邀請碼')),
                ('note', models.CharField(blank=True, help_text='給誰用的、什麼場合發的，只有後台看得到。', max_length=100, verbose_name='備註')),
                ('max_uses', models.PositiveIntegerField(default=1, help_text='0 表示不限次數。', verbose_name='可使用次數')),
                ('used_count', models.PositiveIntegerField(default=0, editable=False, verbose_name='已使用次數')),
                ('valid_from', models.DateTimeField(blank=True, help_text='留空表示立即生效。', null=True, verbose_name='開始生效時間')),
                ('valid_until', models.DateTimeField(blank=True, help_text='留空表示不設定失效時間；填寫時此時間點起即不可使用。', null=True, verbose_name='失效時間')),
                ('is_active', models.BooleanField(default=True, help_text='停用後即使還在有效期間、次數也沒用完，一樣不能用。', verbose_name='啟用')),
                ('created_at', models.DateTimeField(auto_now_add=True, verbose_name='建立時間')),
                ('updated_at', models.DateTimeField(auto_now=True, verbose_name='更新時間')),
            ],
            options={
                'verbose_name': '邀請碼',
                'verbose_name_plural': '邀請碼',
                'ordering': ['-created_at', '-pk'],
                'constraints': [models.CheckConstraint(condition=models.Q(('valid_from__isnull', True), ('valid_until__isnull', True), ('valid_until__gt', models.F('valid_from')), _connector='OR'), name='invite_code_valid_window')],
            },
        ),
        migrations.CreateModel(
            name='InviteRedemption',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('code_snapshot', models.CharField(max_length=20, verbose_name='邀請碼快照')),
                ('redeemed_at', models.DateTimeField(default=django.utils.timezone.now, editable=False, verbose_name='使用時間')),
                ('invite_code', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='redemptions', to='accounts.invitecode', verbose_name='邀請碼')),
                ('user', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name='invite_redemption', to=settings.AUTH_USER_MODEL, verbose_name='會員')),
            ],
            options={
                'verbose_name': '邀請碼使用紀錄',
                'verbose_name_plural': '邀請碼使用紀錄',
                'ordering': ['-redeemed_at', '-pk'],
            },
        ),
    ]
