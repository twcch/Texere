"""提示詞的預設欄位與三個編輯區的細項。

全局提示、角色設定、本章提示都從單一輸入框改成「細項 + 補充內容」；
細項要顯示哪些欄位由後台的「提示詞預設欄位」決定。
"""

import django.db.models.deletion
from django.db import migrations, models


# 沿用記憶庫時期營運端已經調好的那份欄位清單
PRESET_FIELDS = (
    ("global", "世界觀", 1),
    ("global", "時代與地點", 2),
    ("global", "主線走向", 3),
    ("global", "敘事視角", 4),
    ("global", "文風與節奏", 5),
    ("global", "禁則", 6),
    ("character", "身分／定位", 1),
    ("character", "性別", 2),
    ("character", "年齡與外貌", 3),
    ("character", "性格", 4),
    ("character", "來歷", 5),
    ("character", "說話方式", 6),
    ("character", "人際關係", 7),
    ("character", "禁忌", 8),
    ("chapter", "本段劇情", 1),
    ("chapter", "場景與時間", 2),
    ("chapter", "出場人物", 3),
    ("chapter", "衝突與轉折", 4),
    ("chapter", "結尾收束", 5),
    ("chapter", "伏筆與呼應", 6),
    ("chapter", "不可發生的事", 7),
)


def seed_preset_fields(apps, schema_editor):
    """種下三個編輯區的起手欄位。

    後台只要已經有自己維護的欄位就整個跳過——這份清單是起始資料，
    不是每次遷移都要對齊的真相來源。
    """
    PromptPresetField = apps.get_model("books", "PromptPresetField")
    if PromptPresetField.objects.exists():
        return   # 後台已經自己維護過就不再插手
    PromptPresetField.objects.bulk_create(
        PromptPresetField(scope=scope, label=label, sort_order=sort_order)
        for scope, label, sort_order in PRESET_FIELDS
    )


def drop_preset_fields(apps, schema_editor):
    """倒退：只刪掉這裡種下去的那幾列，後台自己加的不動。"""
    PromptPresetField = apps.get_model("books", "PromptPresetField")
    PromptPresetField.objects.filter(
        scope__in=[scope for scope, _, _ in PRESET_FIELDS],
        label__in=[label for _, label, _ in PRESET_FIELDS],
    ).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('books', '0004_character'),
    ]

    operations = [
        migrations.AlterField(
            model_name='book',
            name='global_prompt',
            field=models.TextField(blank=True, help_text='細項之外要交代的話，影響全書每一章的生成。', verbose_name='全局提示・補充內容'),
        ),
        migrations.AlterField(
            model_name='chapter',
            name='prompt',
            field=models.TextField(blank=True, verbose_name='本章提示・補充內容'),
        ),
        migrations.AlterField(
            model_name='character',
            name='profile',
            field=models.TextField(blank=True, help_text='細項之外要交代的話，原樣接在全局提示之後送給模型。', verbose_name='詳細設定・補充內容'),
        ),
        migrations.CreateModel(
            name='BookPromptDetail',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('label', models.CharField(blank=True, max_length=40, verbose_name='欄位')),
                ('value', models.TextField(blank=True, verbose_name='內容')),
                ('sort_order', models.PositiveIntegerField(default=0, verbose_name='排序')),
                ('book', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='prompt_details', to='books.book', verbose_name='作品')),
            ],
            options={
                'verbose_name': '全局提示細項',
                'verbose_name_plural': '全局提示細項',
                'ordering': ['sort_order', 'pk'],
                'abstract': False,
            },
        ),
        migrations.CreateModel(
            name='ChapterPromptDetail',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('label', models.CharField(blank=True, max_length=40, verbose_name='欄位')),
                ('value', models.TextField(blank=True, verbose_name='內容')),
                ('sort_order', models.PositiveIntegerField(default=0, verbose_name='排序')),
                ('chapter', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='prompt_details', to='books.chapter', verbose_name='章節')),
            ],
            options={
                'verbose_name': '本章提示細項',
                'verbose_name_plural': '本章提示細項',
                'ordering': ['sort_order', 'pk'],
                'abstract': False,
            },
        ),
        migrations.CreateModel(
            name='CharacterPromptDetail',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('label', models.CharField(blank=True, max_length=40, verbose_name='欄位')),
                ('value', models.TextField(blank=True, verbose_name='內容')),
                ('sort_order', models.PositiveIntegerField(default=0, verbose_name='排序')),
                ('character', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='prompt_details', to='books.character', verbose_name='角色')),
            ],
            options={
                'verbose_name': '角色設定細項',
                'verbose_name_plural': '角色設定細項',
                'ordering': ['sort_order', 'pk'],
                'abstract': False,
            },
        ),
        migrations.CreateModel(
            name='PromptPresetField',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('scope', models.CharField(choices=[('global', '全局提示'), ('character', '角色設定'), ('chapter', '本章提示')], max_length=12, verbose_name='套用位置')),
                ('label', models.CharField(help_text='例如「世界觀」「說話方式」。', max_length=40, verbose_name='欄位名稱')),
                ('is_active', models.BooleanField(default=True, help_text='停用後不再出現在編輯區；會員已經填過的內容會原樣保留，也照樣寫進提示。', verbose_name='啟用')),
                ('sort_order', models.PositiveIntegerField(default=0, verbose_name='排序')),
            ],
            options={
                'verbose_name': '提示詞預設欄位',
                'verbose_name_plural': '提示詞預設欄位',
                'ordering': ['scope', 'sort_order', 'pk'],
                'constraints': [models.UniqueConstraint(fields=('scope', 'label'), name='uniq_prompt_preset_scope_label')],
            },
        ),
        migrations.RunPython(seed_preset_fields, drop_preset_fields),
    ]
