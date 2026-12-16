"""活動紀錄的第一版資料表。

誰、在哪個 IP 網段、對什麼做了什麼，成功與否。會員刪除後以 SET_NULL 保留當時的
帳號快照，歷史不會因為帳號消失而斷掉。
"""

import django.db.models.deletion
import uuid
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='ActivityLog',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('request_id', models.UUIDField(db_index=True, default=uuid.uuid4, editable=False, verbose_name='請求 ID')),
                ('created_at', models.DateTimeField(auto_now_add=True, db_index=True, verbose_name='時間')),
                ('actor_label', models.CharField(blank=True, help_text='保留當時帳號；會員日後刪除或改名，既有紀錄仍可辨識。', max_length=150, verbose_name='操作者快照')),
                ('category', models.CharField(choices=[('auth', '登入與安全'), ('account', '會員帳號'), ('navigation', '頁面瀏覽'), ('book', '作品與角色'), ('chapter', '章節'), ('memory', '記憶庫'), ('ai', 'AI 生成'), ('billing', '方案與點數'), ('admin', '後台操作'), ('system', '系統事件'), ('http', '其他請求')], db_index=True, max_length=20, verbose_name='分類')),
                ('action', models.CharField(db_index=True, max_length=80, verbose_name='事件代碼')),
                ('description', models.CharField(max_length=255, verbose_name='操作')),
                ('succeeded', models.BooleanField(db_index=True, default=True, verbose_name='成功')),
                ('source', models.CharField(choices=[('web', '網頁'), ('api', 'API'), ('admin', 'Django 後台'), ('system', '系統')], default='web', max_length=12, verbose_name='來源')),
                ('target_type', models.CharField(blank=True, db_index=True, max_length=40, verbose_name='對象類型')),
                ('target_id', models.CharField(blank=True, db_index=True, max_length=64, verbose_name='對象 ID')),
                ('target_repr', models.CharField(blank=True, max_length=200, verbose_name='對象快照')),
                ('route_name', models.CharField(blank=True, max_length=150, verbose_name='路由名稱')),
                ('method', models.CharField(blank=True, max_length=10, verbose_name='HTTP 方法')),
                ('path', models.CharField(blank=True, help_text='不含 query string，避免把搜尋字詞或內容寫入紀錄。', max_length=500, verbose_name='路徑')),
                ('status_code', models.PositiveSmallIntegerField(blank=True, null=True, verbose_name='HTTP 狀態')),
                ('duration_ms', models.PositiveIntegerField(blank=True, null=True, verbose_name='耗時（毫秒）')),
                ('session_fingerprint', models.CharField(blank=True, help_text='由 session key 單向雜湊，只用於串聯匿名操作，不保存 session key。', max_length=32, verbose_name='工作階段指紋')),
                ('ip_address', models.GenericIPAddressField(blank=True, help_text='IPv4 隱去最後一段、IPv6 僅保留 /64，不保存完整位址。', null=True, verbose_name='來源網段')),
                ('user_agent', models.CharField(blank=True, max_length=300, verbose_name='瀏覽器資訊')),
                ('details', models.JSONField(blank=True, default=dict, help_text='只保存欄位名稱、代碼、字數與費用等白名單資料，不保存使用者內容。', verbose_name='安全明細')),
                ('actor', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='activity_logs', to=settings.AUTH_USER_MODEL, verbose_name='操作者')),
            ],
            options={
                'verbose_name': '使用者活動紀錄',
                'verbose_name_plural': '使用者活動紀錄',
                'ordering': ['-created_at', '-pk'],
                'indexes': [models.Index(fields=['actor', '-created_at'], name='audit_actor_time_idx'), models.Index(fields=['action', '-created_at'], name='audit_action_time_idx'), models.Index(fields=['target_type', 'target_id', '-created_at'], name='audit_target_time_idx')],
            },
        ),
    ]
