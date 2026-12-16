"""新增發布與補值返回文案；保留後台自訂文字。"""
from django.core.cache import cache
from django.db import migrations

TEXTS = {'ideas.idle': ('AI 構想：等待主動取得', '需要靈感時再取得 5 個構想，也可以直接寫要求並補完。'),
 'ideas.generate': ('AI 構想：明確付費取得（{cost}）', '取得 5 個構想・最多 {cost} credits'),
 'ideas.refresh_paid': ('AI 構想：明確付費重構（{cost}）', '重新構思・最多 {cost} credits'),
 'ideas.not_charged': ('AI 構想：確認未扣款', '未能取得構想，這次未扣款。輸入內容仍會保留。'),
 'ideas.refunded': ('AI 構想：確認已退款', '未能完成這批構想，預扣 credit 已退回。輸入內容仍會保留。'),
 'ideas.unconfirmed': ('AI 構想：扣款狀態未確認', '尚未確認構想結果與扣款狀態，請查看同批結果；原稿仍會保留。'),
 'publish.preview': ('發布：預覽按鈕', '預覽與發布'),
 'publish.unpublished': ('發布：未發布狀態', '僅作者可見的草稿'),
 'publish.published': ('發布：已有版本狀態', '已有發布版本；修改須重新預覽並發布'),
 'publish.help': ('發布：說明', '這是目前已儲存的草稿。確認發布後，讀者才會看到此版本；後續自動儲存不會改動發布版本。私人作品仍只限作者閱讀。'),
 'publish.loading': ('發布：載入中', '正在儲存並讀取預覽…'),
 'publish.failed': ('發布：失敗', '目前無法發布，請重新預覽後重試。草稿與原發布版本均已保留。'),
 'publish.save_failed': ('發布：儲存失敗', '草稿尚未儲存，請先完成儲存再預覽。'),
 'publish.busy': ('發布：生成中', '章節正在生成，請完成後再預覽與發布。'),
 'publish.success': ('發布：成功', '已發布此版本。後續編輯會保留為草稿。'),
 'publish.unchanged': ('發布：相同稿件', '此稿件已發布，無須再次發布。'),
 'publish.check': ('發布：明確確認', '我已檢查此預覽，確認提供給讀者。'),
 'publish.confirm': ('發布：確認按鈕', '確認發布'),
 'publish.submitting': ('發布：提交中', '正在發布…'),
 'publish.draft_export': ('發布：匯出說明', '下載的是作者目前草稿，可能與讀者看到的發布版本不同。'),
 'publish.draft_edit': ('發布：編輯說明', '此處編輯與 AI 生成皆保存為草稿；請另行預覽與發布。'),
 'task_return.reader_title': ('補值返回：閱讀標題', '返回原章節'),
 'task_return.studio_title': ('補值返回：創作標題', '返回原創作任務'),
 'task_return.reader_note': ('補值返回：閱讀說明', '補值不會自動購買章節；返回後請確認目前售價。'),
 'task_return.studio_note': ('補值返回：創作說明', '金幣入帳後，仍須自行確認購買 credit；返回後再確認 AI 費率與執行。'),
 'task_return.back': ('補值返回：返回按鈕', '返回原任務'),
 'task_return.invalid': ('補值返回：來源失效', '原任務已失效或目前無法存取，請從書櫃重新開啟。'),
 'task_return.save_failed': ('補值返回：草稿無法暫存', '目前無法安全保留原任務，請先完成儲存並複製補完要求，再重試補值。'),
 'task_return.reader_paid': ('補值返回：讀者已入帳（{n}）', '已儲值 {n} 金幣。請返回原章節，確認目前售價後再購買。'),
 'publish.empty': ('發布：空白草稿', '請先寫入章節內容，再預覽並發布。')}


def seed_texts(apps, schema_editor):
    rows = apps.get_model("core", "SiteText").objects.using(schema_editor.connection.alias)
    for key, (description, text) in TEXTS.items():
        rows.get_or_create(key=key, defaults={"description": description, "text": text})
    rows.filter(key="ideas.initial_cost", text="首次開啟會產生建議，最多 {cost} credits；重新構思另行計費。").update(
        text="取得構想最多 {cost} credits；每次重新構思另行計費。")
    cache.delete("core.site_texts")


class Migration(migrations.Migration):
    dependencies = [("core", "0060_book_cover_texts")]
    operations = [migrations.RunPython(seed_texts, migrations.RunPython.noop)]
