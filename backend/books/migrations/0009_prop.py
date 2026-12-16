"""物件設定：房子、法器、信物這類「不是人」的設定。

與角色平行——一樣是細項 + 補充內容、一樣可勾選出場章節，
差別在於它不牽涉人物關係，AI 補完時不附上全局設定、角色與各章劇情。
"""

import django.db.models.deletion
from django.db import migrations, models


# 物件設定編輯區的起手欄位；只在後台還沒有任何物件欄位時種下去
PRESET_FIELDS = (
    ("prop", "類別", 1),
    ("prop", "外觀與材質", 2),
    ("prop", "所在位置", 3),
    ("prop", "來歷", 4),
    ("prop", "功能與用途", 5),
    ("prop", "限制或代價", 6),
    ("prop", "與故事的關聯", 7),
)


def seed_preset_fields(apps, schema_editor):
    """種下物件設定的起手欄位。

    後台只要已經有自己維護的欄位就整個跳過——這份清單是起始資料，
    不是每次遷移都要對齊的真相來源。
    """
    PromptPresetField = apps.get_model("books", "PromptPresetField")
    if PromptPresetField.objects.filter(scope="prop").exists():
        return   # 後台已經自己維護過就不再插手
    PromptPresetField.objects.bulk_create(
        PromptPresetField(scope=scope, label=label, sort_order=sort_order)
        for scope, label, sort_order in PRESET_FIELDS
    )


def drop_preset_fields(apps, schema_editor):
    """倒退：只刪掉這裡種下去的那幾列，後台自己加的不動。"""
    PromptPresetField = apps.get_model("books", "PromptPresetField")
    PromptPresetField.objects.filter(
        scope="prop", label__in=[label for _, label, _ in PRESET_FIELDS]
    ).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('books', '0008_book_private_by_default'),
    ]

    operations = [
        migrations.AlterField(
            model_name='promptpresetfield',
            name='scope',
            field=models.CharField(choices=[('global', '全局提示'), ('character', '角色設定'), ('prop', '物件設定'), ('chapter', '本章提示')], max_length=12, verbose_name='套用位置'),
        ),
        migrations.CreateModel(
            name='Prop',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(max_length=60, verbose_name='物件名')),
                ('summary', models.CharField(blank=True, max_length=200, verbose_name='一句話簡介')),
                ('profile', models.TextField(blank=True, help_text='細項之外要交代的話，原樣接在角色設定之後送給模型。', verbose_name='詳細設定・補充內容')),
                ('sort_order', models.PositiveIntegerField(default=0, verbose_name='排序')),
                ('created_at', models.DateTimeField(auto_now_add=True, verbose_name='建立時間')),
                ('updated_at', models.DateTimeField(auto_now=True, verbose_name='更新時間')),
                ('book', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='props', to='books.book', verbose_name='作品')),
                ('chapters', models.ManyToManyField(blank=True, help_text='只有勾選的章節會帶上這個物件。留白表示全書都在。', related_name='props', to='books.chapter', verbose_name='出現的章節')),
            ],
            options={
                'verbose_name': '物件',
                'verbose_name_plural': '物件',
                'ordering': ['sort_order', 'pk'],
            },
        ),
        migrations.CreateModel(
            name='PropPromptDetail',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('label', models.CharField(blank=True, max_length=40, verbose_name='欄位')),
                ('value', models.TextField(blank=True, verbose_name='內容')),
                ('sort_order', models.PositiveIntegerField(default=0, verbose_name='排序')),
                ('prop', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='prompt_details', to='books.prop', verbose_name='物件')),
            ],
            options={
                'verbose_name': '物件設定細項',
                'verbose_name_plural': '物件設定細項',
                'ordering': ['sort_order', 'pk'],
                'abstract': False,
            },
        ),
        migrations.RunPython(seed_preset_fields, drop_preset_fields),
    ]
