"""角色設定：作品的登場人物，設定會接在全局提示之後一起送給模型。"""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('books', '0003_alter_genre_options_alter_book_genre'),
    ]

    operations = [
        migrations.CreateModel(
            name='Character',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('role', models.CharField(choices=[('lead', '主角'), ('main', '主要角色')], default='main', max_length=8, verbose_name='定位')),
                ('name', models.CharField(max_length=60, verbose_name='角色名')),
                ('summary', models.CharField(blank=True, max_length=200, verbose_name='一句話簡介')),
                ('profile', models.TextField(blank=True, help_text='原樣接在全局提示之後送給模型。', verbose_name='詳細設定')),
                ('sort_order', models.PositiveIntegerField(default=0, verbose_name='排序')),
                ('created_at', models.DateTimeField(auto_now_add=True, verbose_name='建立時間')),
                ('updated_at', models.DateTimeField(auto_now=True, verbose_name='更新時間')),
                ('book', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='characters', to='books.book', verbose_name='作品')),
            ],
            options={
                'verbose_name': '角色',
                'verbose_name_plural': '角色',
                'ordering': ['sort_order', 'pk'],
                'constraints': [models.UniqueConstraint(condition=models.Q(('role', 'lead')), fields=('book',), name='one_lead_per_book')],
            },
        ),
    ]
