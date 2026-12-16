"""清除已沒有任何頁面、表單或腳本引用的文案。

這些鍵是改版前的首頁、舊導覽與舊說明留下來的：程式不再讀取，後台卻仍把它們列為「目前使用」。
`studio.sample_manage` 更早就從預設值拿掉，只留在升級過的資料庫裡，這次一併清除。
沒有資料表或欄位要動，資料庫只需要刪掉這些文案；後台自訂過的也一併刪除。
其他文案與「歷史相容鍵」不動。
"""
from django.core.cache import cache
from django.db import migrations

REMOVED_KEYS = (
    "catalog.tags_invalid",
    "cover.back_library",
    "dialog.ai_fill_empty",
    "dialog.ai_fill_placeholder",
    "dialog.topup",
    "home.cta_primary",
    "home.cta_secondary",
    "home.featured_link",
    "home.featured_title",
    "home.kicker",
    "home.lede",
    "home.plans_link",
    "home.plans_title",
    "home.step1_body",
    "home.step1_title",
    "home.step2_body",
    "home.step2_title",
    "home.step3_body",
    "home.step3_title",
    "ideas.refresh",
    "nav.topup",
    "payment.error_unavailable",
    "plans.demo_purchase_notice",
    "platform.creator_title",
    "platform.credit_title",
    "platform.finished_body",
    "platform.finished_kicker",
    "platform.finished_promo",
    "platform.genre_note",
    "platform.genre_title",
    "platform.long_reads",
    "platform.spotlight",
    "platform.writing_body",
    "publish.scheduling",
    "reader_library.kicker",
    "studio.cost_estimate",
    "studio.sample_manage",
    "ui.account_orders_note",
    "ui.discover_kicker",
    "ui.hero_note_body",
    "ui.hero_note_title",
    "ui.home_private_note",
    "ui.invitation_body",
    "ui.invitation_kicker",
    "ui.invitation_title",
    "ui.resume_label",
    "ui.support_kicker",
)


def remove_texts(apps, schema_editor):
    manager = apps.get_model("core", "SiteText").objects.using(schema_editor.connection.alias)
    manager.filter(key__in=REMOVED_KEYS).delete()
    cache.delete("core.site_texts")


class Migration(migrations.Migration):
    dependencies = [("core", "0083_studio_book_extras_text")]

    operations = [migrations.RunPython(remove_texts, migrations.RunPython.noop)]
