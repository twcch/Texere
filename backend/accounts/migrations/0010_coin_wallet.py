"""新增金幣錢包；保留既有 credits 與歷史現金購買快照。"""
import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("accounts", "0009_cooldown_resets_at_midnight")]

    operations = [
        migrations.AddField(
            model_name="user", name="coins",
            field=models.PositiveBigIntegerField(default=0, verbose_name="金幣餘額"),
        ),
        migrations.RenameField(
            model_name="supportpack", old_name="price_twd", new_name="price_coins",
        ),
        migrations.AlterField(
            model_name="supportpack", name="price_coins",
            field=models.PositiveIntegerField(verbose_name="售價（金幣）"),
        ),
        migrations.AlterModelOptions(
            name="supportpack",
            options={
                "ordering": ["sort_order", "price_coins", "pk"],
                "verbose_name": "贊助禮包", "verbose_name_plural": "贊助禮包",
            },
        ),
        migrations.CreateModel(
            name="CoinTransaction",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("created_at", models.DateTimeField(auto_now_add=True, verbose_name="時間")),
                ("action", models.CharField(max_length=200, verbose_name="項目")),
                ("delta", models.BigIntegerField(verbose_name="金幣增減")),
                ("balance_after", models.PositiveBigIntegerField(verbose_name="異動後金幣餘額")),
                ("user", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="coin_transactions", to=settings.AUTH_USER_MODEL, verbose_name="會員")),
            ],
            options={
                "ordering": ["-created_at", "-pk"],
                "verbose_name": "金幣流水", "verbose_name_plural": "金幣流水",
            },
        ),
        migrations.AlterField(
            model_name="supportpackpurchase", name="price_twd_snapshot",
            field=models.PositiveIntegerField(default=0, verbose_name="舊現金售價快照（新台幣）"),
        ),
        migrations.AddField(
            model_name="supportpackpurchase", name="price_coins_snapshot",
            field=models.PositiveIntegerField(default=0, verbose_name="售價快照（金幣）"),
        ),
        migrations.AddField(
            model_name="supportpackpurchase", name="coins_balance_after",
            field=models.PositiveBigIntegerField(blank=True, null=True, verbose_name="扣款後金幣餘額"),
        ),
        migrations.AddField(
            model_name="supportpackpurchase", name="coin_transaction",
            field=models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="support_pack_purchase", to="accounts.cointransaction", verbose_name="金幣流水"),
        ),
        migrations.AddField(
            model_name="supportpackpurchase", name="request_key",
            field=models.UUIDField(blank=True, editable=False, null=True, verbose_name="購買請求識別碼"),
        ),
        migrations.AddConstraint(
            model_name="supportpackpurchase",
            constraint=models.UniqueConstraint(fields=("user", "request_key"), name="unique_support_purchase_request"),
        ),
    ]
