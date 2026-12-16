"""探索與工作台無障礙文案，保留營運自訂文字。"""
from django.core.cache import cache
from django.db import migrations

TEXTS = {'studio.order_select': ('工作台排序：選擇', '選擇要移動的項目'), 'studio.order_up': ('工作台排序：上移', '上移'), 'studio.order_down': ('工作台排序：下移', '下移'), 'studio.order_saving': ('工作台排序：儲存中', '正在儲存順序…'), 'studio.order_saved': ('工作台排序：已儲存', '順序已儲存。'), 'studio.order_failed': ('工作台排序：失敗', '無法確認儲存結果，畫面已恢復原順序，請重新整理確認後再試。'), 'studio.scope_all': ('工作台出場：全部', '所有章節'), 'studio.scope_selected': ('工作台出場：指定（{n}）', '指定 {n} 章')}
TEXTS.update({'recovery.title': ('帳號找回：設定標題', '帳號備援碼'), 'recovery.forgot': ('帳號找回：入口', '忘記密碼'), 'recovery.code': ('帳號找回：碼欄位', '一次性備援碼'), 'recovery.help': ('帳號找回：說明', '輸入帳號與先前保存的一組備援碼，即可設定新密碼。每組碼只能使用一次。'), 'recovery.legacy': ('帳號找回：舊帳政策', '尚未設定備援碼或已遺失所有備援碼，請聯絡站方人工核身。請勿提供密碼或備援碼給他人。若仍能登入，可從會員中心設定備援碼。'), 'recovery.reset': ('帳號找回：重設', '重設密碼'), 'recovery.success': ('帳號找回：成功', '密碼已重設，此備援碼已失效。請使用新密碼登入。'), 'recovery.invalid': ('帳號找回：失敗', '無法重設密碼。請確認帳號、備援碼，或稍後再試。'), 'recovery.back_login': ('帳號找回：回登入', '返回登入'), 'recovery.back_account': ('帳號找回：回會員', '返回會員中心'), 'recovery.setup_help': ('帳號找回：設定說明', '先保存備援碼，忘記密碼時仍可找回原帳號、稿件與購買紀錄。請存於安全的離線位置或密碼管理工具。'), 'recovery.remaining': ('帳號找回：可用數（{n}）', '目前有 {n} 組可用備援碼。'), 'recovery.rotate_warning': ('帳號找回：換碼提醒', '產生新碼會立即使全部舊碼失效；一般修改密碼後也需要重新設定備援碼。此操作不會更動金幣、credit 或購買紀錄。'), 'recovery.generate': ('帳號找回：產生', '確認密碼並產生 8 組新備援碼'), 'recovery.save_codes': ('帳號找回：保存標題', '請立即保存備援碼'), 'recovery.once': ('帳號找回：只顯示一次', '完整備援碼只在這次顯示，離開後無法再次查看。每組只能使用一次，請勿分享。')})


def seed(apps, schema_editor):
    rows = apps.get_model("core", "SiteText").objects.using(schema_editor.connection.alias)
    for key, (description, text) in TEXTS.items():
        rows.get_or_create(key=key, defaults={"description": description, "text": text})
    cache.delete("core.site_texts")


class Migration(migrations.Migration):
    dependencies = [("core", "0061_publication_task_return_texts")]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
