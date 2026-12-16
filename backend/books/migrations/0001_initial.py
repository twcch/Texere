"""作品的第一版資料表：分類、LLM 模型、作品與章節。

Book 綁擁有者，Chapter 以 (book, order) 唯一——章次是作品內的序號，不是全域流水號。
"""

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='Genre',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(max_length=20, unique=True, verbose_name='名稱')),
                ('is_active', models.BooleanField(default=True, verbose_name='啟用')),
                ('sort_order', models.PositiveIntegerField(default=0, verbose_name='排序')),
            ],
            options={
                'verbose_name': '體裁',
                'verbose_name_plural': '體裁',
                'ordering': ['sort_order', 'name'],
            },
        ),
        migrations.CreateModel(
            name='LlmModel',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(max_length=60, verbose_name='顯示名稱')),
                ('vendor', models.CharField(max_length=40, verbose_name='供應商')),
                ('description', models.CharField(blank=True, max_length=100, verbose_name='一句話描述')),
                ('openrouter_id', models.CharField(help_text='例如 anthropic/claude-sonnet-4.5、openai/gpt-5。', max_length=100, verbose_name='OpenRouter 模型 ID')),
                ('rate_per_kchars', models.PositiveIntegerField(default=10, help_text='依實際生成字數計費：ceil(字數 ÷ 1000 × 費率)。', verbose_name='費率（credits / 千字）')),
                ('is_active', models.BooleanField(default=True, verbose_name='啟用')),
                ('sort_order', models.PositiveIntegerField(default=0, verbose_name='排序')),
            ],
            options={
                'verbose_name': 'LLM 模型',
                'verbose_name_plural': 'LLM 模型',
                'ordering': ['sort_order', 'name'],
            },
        ),
        migrations.CreateModel(
            name='Book',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('title', models.CharField(max_length=100, verbose_name='書名')),
                ('blurb', models.TextField(blank=True, help_text='顯示於書櫃卡片。', verbose_name='簡介')),
                ('global_prompt', models.TextField(blank=True, help_text='影響全書每一章的生成。', verbose_name='全局提示')),
                ('is_public', models.BooleanField(default=True, verbose_name='公開')),
                ('is_finished', models.BooleanField(default=False, verbose_name='已完結')),
                ('created_at', models.DateTimeField(auto_now_add=True, verbose_name='建立時間')),
                ('updated_at', models.DateTimeField(auto_now=True, verbose_name='更新時間')),
                ('owner', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='books', to=settings.AUTH_USER_MODEL, verbose_name='擁有者')),
                ('genre', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, to='books.genre', verbose_name='體裁')),
                ('default_model', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to='books.llmmodel', verbose_name='目前選用模型')),
            ],
            options={
                'verbose_name': '作品',
                'verbose_name_plural': '作品',
                'ordering': ['-updated_at'],
            },
        ),
        migrations.CreateModel(
            name='Chapter',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('order', models.PositiveIntegerField(default=1, verbose_name='章次')),
                ('title', models.CharField(default='未命名', max_length=100, verbose_name='章名')),
                ('prompt', models.TextField(blank=True, verbose_name='本章提示')),
                ('content', models.TextField(blank=True, verbose_name='內文')),
                ('status', models.CharField(choices=[('draft', '草稿'), ('generating', '生成中'), ('done', '已生成')], default='draft', max_length=12, verbose_name='狀態')),
                ('word_count', models.PositiveIntegerField(default=0, verbose_name='字數')),
                ('updated_at', models.DateTimeField(auto_now=True, verbose_name='更新時間')),
                ('book', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='chapters', to='books.book', verbose_name='作品')),
                ('model_used', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to='books.llmmodel', verbose_name='生成模型')),
            ],
            options={
                'verbose_name': '章節',
                'verbose_name_plural': '章節',
                'ordering': ['order'],
                'constraints': [models.UniqueConstraint(fields=('book', 'order'), name='unique_chapter_order')],
            },
        ),
    ]
