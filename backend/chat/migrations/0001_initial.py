"""AI 對話的第一版資料表：Conversation 與 Message。

一則 Conversation 就是一段獨立的記憶邊界，Message 掛在它底下；
AI 那一側連同實扣 credits 一起留著，方便日後對帳。
"""
import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = [
        ("books", "0001_initial"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="Conversation",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("title", models.CharField(blank=True, max_length=60, verbose_name="標題")),
                ("created_at", models.DateTimeField(auto_now_add=True, verbose_name="建立時間")),
                ("updated_at", models.DateTimeField(auto_now=True, verbose_name="最後更新")),
                (
                    "responding_at",
                    models.DateTimeField(
                        blank=True,
                        editable=False,
                        help_text="有值代表正在串流回覆；逾時後自動視為失效，不會把對話鎖死。",
                        null=True,
                        verbose_name="回覆中起始時間",
                    ),
                ),
                (
                    "model",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="chat_conversations",
                        to="books.llmmodel",
                        verbose_name="最後使用的模型",
                    ),
                ),
                (
                    "owner",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="chat_conversations",
                        to=settings.AUTH_USER_MODEL,
                        verbose_name="會員",
                    ),
                ),
            ],
            options={
                "verbose_name": "AI 對話",
                "verbose_name_plural": "AI 對話",
                "ordering": ["-updated_at", "-pk"],
            },
        ),
        migrations.CreateModel(
            name="Message",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                (
                    "role",
                    models.CharField(
                        choices=[("user", "會員"), ("assistant", "AI")],
                        max_length=12,
                        verbose_name="發言者",
                    ),
                ),
                ("content", models.TextField(verbose_name="內容")),
                ("model_name", models.CharField(blank=True, max_length=60, verbose_name="模型")),
                ("charged_credits", models.PositiveIntegerField(default=0, verbose_name="實扣 credits")),
                ("created_at", models.DateTimeField(auto_now_add=True, verbose_name="時間")),
                (
                    "conversation",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="messages",
                        to="chat.conversation",
                        verbose_name="對話",
                    ),
                ),
            ],
            options={
                "verbose_name": "對話訊息",
                "verbose_name_plural": "對話訊息",
                "ordering": ["created_at", "pk"],
            },
        ),
        migrations.AddIndex(
            model_name="conversation",
            index=models.Index(fields=["owner", "-updated_at"], name="chat_conv_owner_time_idx"),
        ),
    ]
