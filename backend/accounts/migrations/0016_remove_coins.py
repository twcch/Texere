"""移除金幣：刪除金幣餘額、金幣流水與禮包購買紀錄上的金幣欄位；credit 禮包改回以新台幣標價。

禮包售價依當下的「每 NT$1 可購買的金幣數」換回新台幣，無條件進位到整數元；比例為 1 時數字不變。
既有 credits、禮包購買紀錄與 credit 流水全數保留；會員手上的金幣餘額依營運決定直接清除、不補償。
保留內容類型，既有的 Django 後台稽核紀錄（LogEntry）與活動紀錄同樣保留。
"""
import math
from decimal import Decimal

from django.db import migrations, models


def convert_pack_prices(apps, schema_editor):
    alias = schema_editor.connection.alias
    config = apps.get_model("core", "SiteConfiguration").objects.using(alias).order_by("pk").first()
    rate = Decimal(config.coins_per_twd) if config is not None and config.coins_per_twd else Decimal(1)
    if rate == 1:
        return
    packs = apps.get_model("accounts", "SupportPack").objects.using(alias)
    for pack_id, price in packs.exclude(price_twd=0).values_list("pk", "price_twd"):
        packs.filter(pk=pack_id).update(price_twd=max(1, math.ceil(Decimal(price) / rate)))


def remove_permissions(apps, schema_editor):
    Permission = apps.get_model("auth", "Permission")
    Permission.objects.using(schema_editor.connection.alias).filter(
        content_type__app_label="accounts", content_type__model="cointransaction",
    ).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0015_user_avatar"),
        # 先移除其他資料表指向金幣流水的外鍵，才能刪除金幣流水。
        ("payments", "0004_remove_coin_topups"),
        ("books", "0033_remove_paid_chapters_and_read_stats"),
        ("shop", "0002_remove_exchange"),
        # 換算禮包售價要讀取當時仍存在的金幣比例設定。
        ("core", "0037_coin_economy"),
    ]

    operations = [
        migrations.RenameField(model_name="supportpack", old_name="price_coins", new_name="price_twd"),
        migrations.AlterField(
            model_name="supportpack",
            name="price_twd",
            field=models.PositiveIntegerField(
                help_text="0 表示免費，會員按下即領取；大於 0 時透過綠界付款，付款確認後才入帳 credits。",
                verbose_name="售價（新台幣）",
            ),
        ),
        migrations.AlterModelOptions(
            name="supportpack",
            options={
                "ordering": ["sort_order", "price_twd", "pk"],
                "verbose_name": "贊助禮包", "verbose_name_plural": "贊助禮包",
            },
        ),
        migrations.RunPython(convert_pack_prices, migrations.RunPython.noop),
        migrations.RemoveField(model_name="supportpackpurchase", name="coin_transaction"),
        migrations.RemoveField(model_name="supportpackpurchase", name="coins_balance_after"),
        migrations.RemoveField(model_name="supportpackpurchase", name="price_coins_snapshot"),
        migrations.AlterField(
            model_name="supportpackpurchase",
            name="price_twd_snapshot",
            field=models.PositiveIntegerField(default=0, verbose_name="售價快照（新台幣）"),
        ),
        migrations.RemoveField(model_name="user", name="coins"),
        migrations.DeleteModel(name="CoinTransaction"),
        migrations.RunPython(remove_permissions, migrations.RunPython.noop),
    ]
