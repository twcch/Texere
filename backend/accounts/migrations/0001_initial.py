"""會員、點數流水與（當時的）方案／點數包資料表。

會員直接繼承 AbstractUser 並掛上 credits 餘額；每一次加減都留一筆 CreditTransaction，
餘額與流水互為對照。方案與點數包後來由贊助禮包取代（見 0005_support_packs）。
"""

import django.contrib.auth.models
import django.contrib.auth.validators
import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = [
        ('auth', '0012_alter_user_first_name_max_length'),
    ]

    operations = [
        migrations.CreateModel(
            name='CreditPack',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('credits', models.PositiveIntegerField(verbose_name='credits 數')),
                ('price_twd', models.PositiveIntegerField(verbose_name='售價（新台幣）')),
                ('is_active', models.BooleanField(default=True, verbose_name='啟用')),
                ('sort_order', models.PositiveIntegerField(default=0, verbose_name='排序')),
            ],
            options={
                'verbose_name': '加值包',
                'verbose_name_plural': '加值包',
                'ordering': ['sort_order', 'credits'],
            },
        ),
        migrations.CreateModel(
            name='Plan',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(max_length=30, unique=True, verbose_name='方案名稱')),
                ('price_twd', models.PositiveIntegerField(default=0, help_text='0 表示免費方案。', verbose_name='月費（新台幣）')),
                ('monthly_credits', models.PositiveIntegerField(default=300, verbose_name='每月配額 credits')),
                ('brief', models.CharField(blank=True, max_length=100, verbose_name='一句話簡介')),
                ('features', models.TextField(blank=True, help_text='一行一項，會依序顯示在方案卡片。', verbose_name='特色清單')),
                ('is_popular', models.BooleanField(default=False, verbose_name='標示為最受歡迎')),
                ('is_default', models.BooleanField(default=False, help_text='註冊時自動套用並發給每月配額。', verbose_name='新會員預設方案')),
                ('is_active', models.BooleanField(default=True, verbose_name='啟用')),
                ('sort_order', models.PositiveIntegerField(default=0, verbose_name='排序')),
            ],
            options={
                'verbose_name': '訂閱方案',
                'verbose_name_plural': '訂閱方案',
                'ordering': ['sort_order', 'price_twd'],
            },
        ),
        migrations.CreateModel(
            name='User',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('password', models.CharField(max_length=128, verbose_name='password')),
                ('last_login', models.DateTimeField(blank=True, null=True, verbose_name='last login')),
                ('is_superuser', models.BooleanField(default=False, help_text='Designates that this user has all permissions without explicitly assigning them.', verbose_name='superuser status')),
                ('username', models.CharField(error_messages={'unique': 'A user with that username already exists.'}, help_text='Required. 150 characters or fewer. Letters, digits and @/./+/-/_ only.', max_length=150, unique=True, validators=[django.contrib.auth.validators.UnicodeUsernameValidator()], verbose_name='username')),
                ('first_name', models.CharField(blank=True, max_length=150, verbose_name='first name')),
                ('last_name', models.CharField(blank=True, max_length=150, verbose_name='last name')),
                ('email', models.EmailField(blank=True, max_length=254, verbose_name='email address')),
                ('is_staff', models.BooleanField(default=False, help_text='Designates whether the user can log into this admin site.', verbose_name='staff status')),
                ('is_active', models.BooleanField(default=True, help_text='Designates whether this user should be treated as active. Unselect this instead of deleting accounts.', verbose_name='active')),
                ('date_joined', models.DateTimeField(default=django.utils.timezone.now, verbose_name='date joined')),
                ('pen_name', models.CharField(blank=True, help_text='對外顯示的作者名，未填時顯示帳號。', max_length=50, verbose_name='筆名')),
                ('credits', models.IntegerField(default=0, verbose_name='credits 餘額')),
                ('groups', models.ManyToManyField(blank=True, help_text='The groups this user belongs to. A user will get all permissions granted to each of their groups.', related_name='user_set', related_query_name='user', to='auth.group', verbose_name='groups')),
                ('user_permissions', models.ManyToManyField(blank=True, help_text='Specific permissions for this user.', related_name='user_set', related_query_name='user', to='auth.permission', verbose_name='user permissions')),
                ('plan', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='users', to='accounts.plan', verbose_name='訂閱方案')),
            ],
            options={
                'verbose_name': '會員',
                'verbose_name_plural': '會員',
                'abstract': False,
            },
            managers=[
                ('objects', django.contrib.auth.models.UserManager()),
            ],
        ),
        migrations.CreateModel(
            name='CreditTransaction',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('created_at', models.DateTimeField(auto_now_add=True, verbose_name='時間')),
                ('action', models.CharField(max_length=200, verbose_name='項目')),
                ('model_name', models.CharField(default='—', max_length=100, verbose_name='模型')),
                ('delta', models.IntegerField(verbose_name='credits 增減')),
                ('user', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='transactions', to=settings.AUTH_USER_MODEL, verbose_name='會員')),
            ],
            options={
                'verbose_name': '用量紀錄',
                'verbose_name_plural': '用量紀錄',
                'ordering': ['-created_at'],
            },
        ),
    ]
