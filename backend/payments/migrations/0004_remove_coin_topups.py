"""移除金幣儲值：新訂單一律是 credit 禮包，舊制儲值單只留現金付款的對帳紀錄。

舊制儲值單（coin_topup）保留金額、綠界交易編號、狀態與時間；當年入帳的金幣流水連結與
金幣數量、兌換比例快照一併移除。之後若再收到這類訂單的付款成功，會轉待人工處理而不入帳。
"""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("payments", "0003_paymentorder_return_task"),
    ]

    operations = [
        migrations.RemoveConstraint(model_name="paymentorder", name="payment_order_paid_has_ledger"),
        migrations.RemoveConstraint(model_name="paymentorder", name="payment_order_kind_matches_payload"),
        migrations.RemoveField(model_name="paymentorder", name="coin_transaction"),
        migrations.RemoveField(model_name="paymentorder", name="coins"),
        migrations.RemoveField(model_name="paymentorder", name="coins_per_twd"),
        migrations.AlterField(
            model_name="paymentorder",
            name="kind",
            field=models.CharField(
                choices=[("support_pack", "credit 禮包"), ("coin_topup", "舊制儲值（已停用）")],
                default="support_pack", max_length=20, verbose_name="訂單類型",
            ),
        ),
        migrations.AddConstraint(
            model_name="paymentorder",
            constraint=models.CheckConstraint(
                condition=(
                    ~models.Q(status="paid")
                    | models.Q(kind="support_pack", purchase__isnull=False)
                    | models.Q(kind="coin_topup")
                ),
                name="payment_order_paid_has_ledger",
            ),
        ),
        migrations.AddConstraint(
            model_name="paymentorder",
            constraint=models.CheckConstraint(
                condition=(
                    models.Q(kind="support_pack", support_pack__isnull=False)
                    | models.Q(kind="coin_topup", support_pack__isnull=True, credits=0, purchase__isnull=True)
                ),
                name="payment_order_kind_matches_payload",
            ),
        ),
    ]
