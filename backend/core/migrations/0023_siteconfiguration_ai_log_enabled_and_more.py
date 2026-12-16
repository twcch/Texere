"""AI 呼叫記錄鏈的三個旋鈕：開關、單筆保存字數上限、保留天數。

記錄鏈存的是完整提示與模型輸出，量大且敏感，所以留給營運端自己決定要不要留、
留多長、留多久（保留天數 0 表示永久保留，見 purge_ai_logs 指令）。
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0022_ai_fill_naming_hint'),
    ]

    operations = [
        migrations.AddField(
            model_name='siteconfiguration',
            name='ai_log_enabled',
            field=models.BooleanField(default=True, help_text='開啟後，每一次呼叫模型的完整提示詞與模型輸出都會保存到後台「AI 呼叫記錄鏈」。這些內容包含會員的創作與提示，僅 superuser 可查看。', verbose_name='記錄 AI 呼叫記錄鏈'),
        ),
        migrations.AddField(
            model_name='siteconfiguration',
            name='ai_log_max_chars',
            field=models.PositiveIntegerField(default=200000, help_text='提示或輸出超過此長度時只留前段並標記已截斷。0 表示不額外限制。', verbose_name='單筆記錄保存字數上限'),
        ),
        migrations.AddField(
            model_name='siteconfiguration',
            name='ai_log_retention_days',
            field=models.PositiveIntegerField(default=90, help_text='超過天數的記錄由 purge_ai_logs 指令清除。0 表示永久保留。', verbose_name='AI 記錄鏈保留天數'),
        ),
    ]
