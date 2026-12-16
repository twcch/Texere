"""保留舊現金禮包單；新增金幣儲值與對應帳本約束。"""
import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0010_coin_wallet"),
        ("payments", "0001_payment_orders"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="paymentorder", name="payment_order_paid_has_purchase",
        ),
        # 新欄位先以舊制填入所有既有訂單，最後才改新訂單的預設值。
        migrations.AddField(
            model_name="paymentorder", name="kind",
            field=models.CharField(
                choices=[("support_pack", "舊制現金禮包"), ("coin_topup", "金幣儲值")],
                default="support_pack", max_length=20, verbose_name="訂單類型",
            ),
        ),
        migrations.AlterField(
            model_name="paymentorder", name="support_pack",
            field=models.ForeignKey(
                blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                related_name="payment_orders", to="accounts.supportpack", verbose_name="贊助禮包",
            ),
        ),
        migrations.AlterField(
            model_name="paymentorder", name="support_pack_name",
            field=models.CharField(blank=True, max_length=60, verbose_name="禮包名稱快照"),
        ),
        migrations.AlterField(
            model_name="paymentorder", name="credits",
            field=models.PositiveIntegerField(default=0, verbose_name="入帳 credits 快照"),
        ),
        migrations.AddField(
            model_name="paymentorder", name="coins",
            field=models.PositiveBigIntegerField(default=0, verbose_name="入帳金幣快照"),
        ),
        migrations.AddField(
            model_name="paymentorder", name="coins_per_twd",
            field=models.DecimalField(
                blank=True, null=True, max_digits=12, decimal_places=4,
                verbose_name="每 NT$1 兌換金幣快照",
            ),
        ),
        migrations.AddField(
            model_name="paymentorder", name="coin_transaction",
            field=models.OneToOneField(
                blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                related_name="payment_order", to="accounts.cointransaction", verbose_name="金幣入帳紀錄",
            ),
        ),
        migrations.AddConstraint(
            model_name="paymentorder",
            constraint=models.CheckConstraint(
                condition=(
                    ~models.Q(status="paid")
                    | models.Q(kind="support_pack", purchase__isnull=False)
                    | models.Q(kind="coin_topup", coin_transaction__isnull=False)
                ),
                name="payment_order_paid_has_ledger",
            ),
        ),
        migrations.AddConstraint(
            model_name="paymentorder",
            constraint=models.CheckConstraint(
                condition=(
                    models.Q(
                        kind="support_pack", support_pack__isnull=False,
                        coins=0, coins_per_twd__isnull=True, coin_transaction__isnull=True,
                    )
                    | models.Q(
                        kind="coin_topup", support_pack__isnull=True, credits=0,
                        coins__gt=0, coins_per_twd__isnull=False,
                        coins_per_twd__gt=0, purchase__isnull=True,
                    )
                ),
                name="payment_order_kind_matches_payload",
            ),
        ),
        migrations.AlterField(
            model_name="paymentorder", name="kind",
            field=models.CharField(
                choices=[("support_pack", "舊制現金禮包"), ("coin_topup", "金幣儲值")],
                default="coin_topup", max_length=20, verbose_name="訂單類型",
            ),
        ),
    ]
