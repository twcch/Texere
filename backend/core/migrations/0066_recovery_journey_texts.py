"""補齊人工受理與任務接續文案，保留既有自訂內容。"""
from django.core.cache import cache
from django.db import migrations

TEXTS = {'support.title': ('帳號找回：人工受理入口', '申請人工核身'),
 'support.help': ('人工核身：說明', '未設定備援碼或已遺失全部備援碼，可在此提交申請，由站方人工受理。申請本身不會變更密碼、稿件、購買紀錄或餘額。'),
 'support.account_name': ('人工核身：帳號欄位', '需要找回的帳號'),
 'support.contact_email': ('人工核身：聯絡欄位', '可聯絡你的信箱（不作為身分證明）'),
 'support.details': ('人工核身：說明欄位', '遇到的問題（選填）'),
 'support.safety': ('人工核身：資料提醒', '請勿填寫密碼、備援碼、證件或付款卡號。聯絡信箱不代表帳號所有權，仍須由站方另行核實。'),
 'support.submit': ('人工核身：送出', '送出人工核身申請'),
 'support.received': ('人工核身：已收件', '已收到申請'),
 'support.receipt': ('人工核身：案件編號', '請保存案件編號：'),
 'support.next': ('人工核身：受理下一步', '站方將依你填寫的聯絡信箱人工受理；此頁不會寄送自動重設密碼信。收件不表示帳號存在或核身通過。請保留案件編號供後續聯繫。'),
 'support.another': ('人工核身：另一申請', '填寫另一份申請'),
 'support.back': ('人工核身：返回', '返回備援碼找回'),
 'support.conflict': ('人工核身：識別碼衝突', '送出識別碼已用於其他申請，已換發新識別碼。原文已保留，請確認後再送出。'),
 'support.throttled': ('人工核身：節流', '申請次數較多，請稍後再試。原文已保留，請勿重複送出相同申請。'),
 'support.busy': ('人工核身：忙碌', '暫時無法受理，原文已保留。請稍後以同一次申請重試。'),
 'journey.invite_notice': ('創作入口：邀請制預告', '目前註冊採邀請制，請先取得有效邀請碼；沒有邀請碼仍可閱讀公開作品。'),
 'journey.back_reading': ('周邊頁面：回原章', '返回原閱讀章節'),
 'journey.back_book': ('周邊頁面：回原作', '返回原作品'),
 'journey.back_discovery': ('周邊頁面：回探索', '返回原探索頁面'),
 'journey.navigation': ('周邊頁面：返回導覽名稱', '接續原任務')}


def seed(apps, schema_editor):
    rows = apps.get_model("core", "SiteText").objects.using(schema_editor.connection.alias)
    for key, (description, text) in TEXTS.items():
        rows.get_or_create(key=key, defaults={"description": description, "text": text})
    cache.delete("core.site_texts")


class Migration(migrations.Migration):
    dependencies = [("core", "0065_editing_ux_texts")]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
