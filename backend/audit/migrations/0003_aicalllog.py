"""AI 呼叫記錄鏈：每一次送給模型的完整提示與模型的完整輸出。

與活動紀錄分開存，因為它又大又敏感——後台只有 superuser 看得到全文。
"""

import django.db.models.deletion
import uuid
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('audit', '0002_billing_label'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='AiCallLog',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('request_id', models.UUIDField(db_index=True, default=uuid.uuid4, editable=False, help_text='與同一次請求的活動紀錄相同，用來串起整條記錄鏈。', verbose_name='請求 ID')),
                ('created_at', models.DateTimeField(auto_now_add=True, db_index=True, verbose_name='送出時間')),
                ('finished_at', models.DateTimeField(blank=True, null=True, verbose_name='回應完成時間')),
                ('duration_ms', models.PositiveIntegerField(blank=True, null=True, verbose_name='耗時（毫秒）')),
                ('actor_label', models.CharField(blank=True, max_length=150, verbose_name='使用者快照')),
                ('purpose', models.CharField(choices=[('chapter_generation', '章節生成'), ('chapter_expansion', '章節擴寫'), ('book_prompt_fill', 'AI 補全局提示'), ('character_prompt_fill', 'AI 補角色設定'), ('chapter_prompt_fill', 'AI 擬章節提示'), ('other', '其他')], db_index=True, default='other', max_length=32, verbose_name='用途')),
                ('status', models.CharField(choices=[('pending', '進行中'), ('succeeded', '成功'), ('failed', '失敗'), ('disconnected', '中途斷線')], db_index=True, default='pending', max_length=16, verbose_name='狀態')),
                ('target_type', models.CharField(blank=True, db_index=True, max_length=40, verbose_name='對象類型')),
                ('target_id', models.CharField(blank=True, db_index=True, max_length=64, verbose_name='對象 ID')),
                ('target_repr', models.CharField(blank=True, max_length=200, verbose_name='對象快照')),
                ('provider', models.CharField(blank=True, default='openrouter', max_length=40, verbose_name='供應商')),
                ('endpoint', models.CharField(blank=True, max_length=300, verbose_name='呼叫位址')),
                ('model_ref', models.CharField(blank=True, db_index=True, help_text='實際送給供應商的模型代號，例如 anthropic/claude-sonnet-4.5。', max_length=100, verbose_name='模型 ID')),
                ('model_name', models.CharField(blank=True, max_length=60, verbose_name='模型顯示名稱')),
                ('model_pk', models.PositiveIntegerField(blank=True, null=True, verbose_name='後台模型編號')),
                ('streaming', models.BooleanField(default=False, verbose_name='串流')),
                ('request_messages', models.JSONField(blank=True, default=list, help_text='完整的 messages 陣列原文，含 system 與 user 訊息。', verbose_name='送出的提示（messages）')),
                ('request_params', models.JSONField(blank=True, default=dict, help_text='model、max_tokens、stream 等；不含 API Key 與任何 header。', verbose_name='送出的參數')),
                ('prompt_chars', models.PositiveIntegerField(default=0, verbose_name='提示字數')),
                ('message_count', models.PositiveSmallIntegerField(default=0, verbose_name='訊息則數')),
                ('http_status', models.PositiveSmallIntegerField(blank=True, null=True, verbose_name='HTTP 狀態')),
                ('response_text', models.TextField(blank=True, help_text='串流則為逐段拼回的完整內容；失敗時保留已收到的片段。', verbose_name='模型輸出原文')),
                ('response_chars', models.PositiveIntegerField(default=0, verbose_name='輸出字數')),
                ('response_meta', models.JSONField(blank=True, default=dict, help_text='finish_reason、usage（token 用量）、供應商回傳的 id 等。', verbose_name='回應中繼資料')),
                ('stream_chunks', models.PositiveIntegerField(default=0, verbose_name='串流段數')),
                ('error_type', models.CharField(blank=True, max_length=80, verbose_name='錯誤類型')),
                ('error_message', models.TextField(blank=True, verbose_name='錯誤訊息')),
                ('estimated_credits', models.PositiveIntegerField(blank=True, null=True, verbose_name='預扣 credits')),
                ('charged_credits', models.PositiveIntegerField(blank=True, null=True, verbose_name='實扣 credits')),
                ('truncated', models.BooleanField(default=False, help_text='提示或輸出超過保存上限時，只留前段並標記於此。', verbose_name='內容已截斷')),
                ('actor', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='ai_call_logs', to=settings.AUTH_USER_MODEL, verbose_name='使用者')),
            ],
            options={
                'verbose_name': 'AI 呼叫記錄鏈',
                'verbose_name_plural': 'AI 呼叫記錄鏈',
                'ordering': ['-created_at', '-pk'],
                'indexes': [models.Index(fields=['actor', '-created_at'], name='ailog_actor_time_idx'), models.Index(fields=['purpose', '-created_at'], name='ailog_purpose_time_idx'), models.Index(fields=['status', '-created_at'], name='ailog_status_time_idx'), models.Index(fields=['target_type', 'target_id', '-created_at'], name='ailog_target_time_idx')],
            },
        ),
    ]
