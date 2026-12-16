"""移除金幣、金幣兌換、付費章節與作品經營後，清理全站設定與文案。

* 刪除「每 NT$1 可購買的金幣數」與「章節收益稅率」兩個設定。
* 刪除只服務已移除功能的文案（金幣、兌換、章節收益、作品經營、價格篩選、試閱與讀者補值）。
* 仍是舊預設值、提到金幣或試閱的文案改成新版；後台自訂過的內容不動。
* 補上 credit 禮包現金付款需要的新文案；已存在的鍵不覆寫。

舊文字與新文字寫死在這裡而不是匯入 defaults，避免日後改預設值時改變這個遷移的語意。
"""
from django.core.cache import cache
from django.db import migrations, models
from django.db.models import Q

REMOVED_PREFIXES = ("coin.", "shop.", "revenue.", "insights.")
REMOVED_KEYS = (
    "nav.coins", "nav.exchange", "seo.shop_description",
    "discovery.price", "discovery.all_prices", "discovery.free", "discovery.paid",
    "reader_library.progress_locked", "catalog.chapter_price",
    "task_return.reader_title", "task_return.reader_note", "task_return.reader_paid",
)
REPLACEMENTS = {
    "footer.col_wallet": ("金幣與 credit", "credit 儲值"),
    "task_return.studio_note": (
        "金幣入帳後，仍須自行確認購買 credit；返回後再確認 AI 費率與執行。",
        "付款確認、credit 入帳後即可返回原任務；返回後請再確認 AI 費率與執行。",
    ),
    "recovery.rotate_warning": (
        "產生新碼會立即使全部舊碼失效；一般修改密碼後也需要重新設定備援碼。此操作不會更動金幣、credit 或購買紀錄。",
        "產生新碼會立即使全部舊碼失效；一般修改密碼後也需要重新設定備援碼。此操作不會更動 credit 或購買紀錄。",
    ),
    "account.lifecycle_note": (
        "你可以下載自己的資料副本，或停用帳號。停用後作品不再對外顯示，金幣、credit 與購買紀錄仍會保留。",
        "你可以下載自己的資料副本，或停用帳號。停用後作品不再對外顯示，credit 與購買紀錄仍會保留。",
    ),
    "account.deactivate_lede": (
        "停用後會立即登出且無法再登入；你的作品不再對外顯示。金幣、credit、購買與訂單紀錄依法保留。"
        "日後要恢復使用，請透過人工核身聯絡站方。",
        "停用後會立即登出且無法再登入；你的作品不再對外顯示。credit、購買與訂單紀錄依法保留。"
        "日後要恢復使用，請透過人工核身聯絡站方。",
    ),
    "reader.resume_note": ("閱讀位置只保存在此瀏覽器，閱讀試閱內容不會更新紀錄。", "閱讀位置只保存在此瀏覽器。"),
    "reader_library.sync_note": (
        "閱讀位置會同步到會員帳號。只有實際閱讀時才更新；試閱不會覆寫完整進度。",
        "閱讀位置會同步到會員帳號，只有實際閱讀時才更新。",
    ),
}
DESCRIPTION_REPLACEMENTS = {
    "footer.col_wallet": ("頁尾：金幣與 credit 欄標題", "頁尾：credit 儲值欄標題"),
}
NEW_TEXTS = {
    "plans.error_payment_required": (
        "禮包購買錯誤：需要付款",
        "這個 credit 禮包需要付款，請按「購買 credit 禮包」前往綠界完成付款。",
    ),
    "plans.error_request_key_conflict": (
        "禮包購買錯誤：購買資料已更新",
        "購買資料已更新，請重新載入禮包頁後再試一次。",
    ),
    "plans.claim_free": ("credit 禮包頁：免費領取按鈕", "免費領取"),
    "account.orders_note": (
        "會員中心：付款訂單範圍",
        "列出購買 credit 禮包的現金付款訂單，以及已停用的舊制儲值紀錄；每頁 10 筆，可翻頁查看較早的紀錄。",
    ),
    "payment.label_item": ("付款訂單：項目欄位", "付款項目"),
    "payment.retired_topup_note": (
        "訂單頁：舊制儲值說明",
        "這是已停用的舊制儲值紀錄，只保留付款資訊供對帳；如有疑問請聯絡站方。",
    ),
}


def update_texts(apps, schema_editor):
    manager = apps.get_model("core", "SiteText").objects.using(schema_editor.connection.alias)
    removed = Q(key__in=REMOVED_KEYS)
    for prefix in REMOVED_PREFIXES:
        removed |= Q(key__startswith=prefix)
    manager.filter(removed).delete()
    for key, (old, new) in REPLACEMENTS.items():
        manager.filter(key=key, text=old).update(text=new)
    for key, (old, new) in DESCRIPTION_REPLACEMENTS.items():
        manager.filter(key=key, description=old).update(description=new)
    for key, (description, text) in NEW_TEXTS.items():
        manager.get_or_create(key=key, defaults={"description": description, "text": text})
    cache.delete("core.site_texts")


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0081_remove_ranking_texts"),
        # 禮包售價要先依金幣比例換回新台幣，才能刪除比例設定。
        ("accounts", "0016_remove_coins"),
    ]

    operations = [
        migrations.RemoveConstraint(model_name="siteconfiguration", name="site_coins_per_twd_positive"),
        migrations.RemoveConstraint(model_name="siteconfiguration", name="site_chapter_tax_percent_range"),
        migrations.RemoveField(model_name="siteconfiguration", name="coins_per_twd"),
        migrations.RemoveField(model_name="siteconfiguration", name="chapter_tax_percent"),
        migrations.AlterField(
            model_name="siteconfiguration",
            name="activity_log_retention_days",
            field=models.PositiveIntegerField(
                db_default=180, default=180,
                help_text="超過天數的活動紀錄由 purge_activity_logs 指令清除；credit 與購買的帳本不受影響。0 表示永久保留。",
                verbose_name="活動紀錄保留天數",
            ),
        ),
        migrations.RunPython(update_texts, migrations.RunPython.noop),
    ]
