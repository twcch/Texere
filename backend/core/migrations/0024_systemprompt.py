
"""系統提示詞：把原本寫死在 books.services 的三段 system 提示搬進後台可編輯。"""
from django.core.cache import cache
from django.db import migrations, models

from core.prompt_defaults import DEFAULT_SYSTEM_PROMPTS


def seed(apps, schema_editor):
    """補上這次新增的文案。用 get_or_create：既有的 key 不覆寫。"""
    SystemPrompt = apps.get_model("core", "SystemPrompt")
    for order, (key, (name, description, text)) in enumerate(
        DEFAULT_SYSTEM_PROMPTS.items(), start=1
    ):
        SystemPrompt.objects.get_or_create(
            key=key,
            defaults={
                "name": name,
                "description": description,
                "text": text,
                "sort_order": order,
            },
        )
    cache.delete("core.system_prompts")


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0023_siteconfiguration_ai_log_enabled_and_more'),
    ]

    operations = [
        migrations.CreateModel(
            name='SystemPrompt',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('key', models.CharField(max_length=100, unique=True, verbose_name='識別鍵')),
                ('name', models.CharField(max_length=100, verbose_name='名稱')),
                ('description', models.TextField(blank=True, verbose_name='用途說明')),
                ('text', models.TextField(blank=True, help_text='留空表示改用程式內建的預設提示，不會送出空的 system 訊息。', verbose_name='提示內容')),
                ('sort_order', models.PositiveIntegerField(default=0, verbose_name='排序')),
                ('updated_at', models.DateTimeField(auto_now=True, verbose_name='最後更新')),
            ],
            options={
                'verbose_name': '系統提示詞',
                'verbose_name_plural': '系統提示詞',
                'ordering': ['sort_order', 'key'],
            },
        ),
        migrations.RunPython(seed, migrations.RunPython.noop),
    ]
