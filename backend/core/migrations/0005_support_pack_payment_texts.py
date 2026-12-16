"""贊助禮包的付款流程文案：購買按鈕、確認訊息與尚未串接金流的提醒。"""
from django.core.cache import cache
from django.db import migrations


TEXTS = {
    "plans.demo_purchase_notice": (
        "贊助禮包頁：開發環境模擬購買提醒",
        "目前為開發示範模式；按下購買會直接模擬付款完成。正式環境預設停用，需串接金流後才能入帳。",
    ),
    "plans.payment_unavailable": (
        "贊助禮包頁：金流未啟用按鈕",
        "金流尚未啟用",
    ),
    "plans.payment_unavailable_message": (
        "贊助禮包頁：拒絕未驗證付款訊息",
        "目前尚未啟用正式金流，這次沒有扣款，也沒有入帳 credits。",
    ),
}


def add_payment_texts(apps, schema_editor):
    """補上這次新增的文案。用 get_or_create：既有的 key 不覆寫。"""
    SiteText = apps.get_model("core", "SiteText")
    for key, (description, text) in TEXTS.items():
        SiteText.objects.get_or_create(
            key=key,
            defaults={"description": description, "text": text},
        )
    cache.delete("core.site_texts")


def remove_payment_texts(apps, schema_editor):
    """倒退：刪掉這次新增的文案。"""
    SiteText = apps.get_model("core", "SiteText")
    for key, (description, text) in TEXTS.items():
        SiteText.objects.filter(
            key=key,
            description=description,
            text=text,
        ).delete()
    cache.delete("core.site_texts")


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0004_support_pack_site_texts"),
    ]

    operations = [
        migrations.RunPython(add_payment_texts, remove_payment_texts),
    ]
