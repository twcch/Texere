"""全站設定與網站文案的第一版資料表。

SiteText 以 key 對應一段前台文字，營運端只改內容不改 key；
SiteConfiguration 是全站唯一一筆的設定（含 OpenRouter 金鑰），一律經 get() 取用。
"""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = [
        ('books', '0001_initial'),
    ]

    operations = [
        migrations.CreateModel(
            name='SiteText',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('key', models.CharField(max_length=100, unique=True, verbose_name='識別鍵')),
                ('description', models.CharField(blank=True, max_length=200, verbose_name='位置說明')),
                ('text', models.TextField(verbose_name='文字內容')),
            ],
            options={
                'verbose_name': '網站文案',
                'verbose_name_plural': '網站文案',
                'ordering': ['key'],
            },
        ),
        migrations.CreateModel(
            name='SiteConfiguration',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('site_name', models.CharField(default='織章', max_length=50, verbose_name='網站名稱')),
                ('site_name_latin', models.CharField(default='INKLOOM', max_length=50, verbose_name='網站英文名')),
                ('openrouter_api_key', models.CharField(blank=True, help_text='於 https://openrouter.ai/keys 取得。未設定時無法生成章節。', max_length=200, verbose_name='OpenRouter API Key')),
                ('openrouter_base_url', models.URLField(default='https://openrouter.ai/api/v1', help_text='一般不需修改。', verbose_name='OpenRouter API 位址')),
                ('llm_max_tokens', models.PositiveIntegerField(default=8192, help_text='傳給模型的 max_tokens，避免單次生成失控。', verbose_name='單章生成 token 上限')),
                ('default_chapter_chars', models.PositiveIntegerField(default=2000, help_text='用於畫面上的費用預估（實際仍依生成字數計費）。', verbose_name='預估單章字數')),
                ('suggest_cost', models.PositiveIntegerField(default=3, verbose_name='AI 擬提示每次扣除 credits')),
                ('suggest_model', models.ForeignKey(blank=True, help_text='未設定時使用費率最低的啟用模型。', null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to='books.llmmodel', verbose_name='AI 擬提示使用模型')),
            ],
            options={
                'verbose_name': '全站設定',
                'verbose_name_plural': '全站設定',
            },
        ),
    ]
