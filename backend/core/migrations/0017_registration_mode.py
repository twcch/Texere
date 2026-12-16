"""註冊開放模式：開放註冊／限邀請碼／完全關閉，三選一。"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0016_back_to_top_text'),
    ]

    operations = [
        migrations.AddField(
            model_name='siteconfiguration',
            name='registration_mode',
            field=models.CharField(choices=[('open', '開放註冊'), ('invite', '僅限邀請註冊'), ('closed', '禁止註冊')], default='open', help_text='開放註冊：任何人都能註冊。僅限邀請註冊：註冊時必須填寫有效的邀請碼（在「邀請碼」建立）。禁止註冊：關閉註冊入口，沒有人可以註冊。', max_length=10, verbose_name='註冊設定'),
        ),
    ]
