"""補齊模型呼叫收費說明，只更新仍是舊預設的文案。"""
from django.core.cache import cache
from django.db import migrations

TEXTS = {'gen.restored_paid': ('生成錯誤：已還原舊稿且新片段已收費', '已還原本章原有內容；已交付的新稿片段依實際字數計費。'),
 'gen.partial_paid': ('生成錯誤：保留已收費片段', '已生成的片段保留為草稿，並依實際收到的字數計費。'),
 'tx.character_ai_notes': ('角色 AI 註記：credit 流水（{no}、{title}）', '角色 AI 註記（{no}〈{title}〉）'),
 'studio.generation_costs': ('章節生成：實際費用（{body}、{notes}、{total}）',
                             '本次使用 {total} credits：正文 {body}、角色 AI 註記 {notes}。'),
 'studio.generation_cost_estimate': ('章節生成：預扣上限明細（{body}、{notes}、{total}）',
                                     '本次最多 {total} credits：正文 {body}、角色 AI 註記 {notes}。'),
 'studio.character_ai_notes_cost_hint': ('章節生成：角色註記預扣上限（{n}）',
                                         '正文完成後另行評估角色進程，最多 {n} credits，已計入本次上限。即使無需新增註記，成功檢查仍至少 1 '
                                         'credit；註記失敗退回該項預扣。'),
 'studio.character_ai_notes_no_cost': ('章節生成：沒有帶入角色', '本章沒有帶入角色，不呼叫角色 AI 註記模型。'),
 'studio.character_ai_notes_hint': ('工作台：角色 AI 註記說明',
                                    '成功生成章節後，AI 會另外評估並補記角色變化，此次模型呼叫使用 credit，已列入生成費用上限。你也可以自行編修；AI 補完提示不會更動這裡。'),
 'studio.character_ai_notes_warning': ('工作台：角色 AI 註記更新失敗', '章節已生成，角色 AI 註記未能更新；註記預扣已退回，正文費用保留。你可以直接手動補記。'),
 'studio.estimate_value': ('工作台：預扣上限（{n}）', '最多 {n} credits'),
 'ui.studio_generation_hint': ('創作工作台：生成操作說明', '先整理本章提示，再生成或改寫內文。正文與角色 AI 註記分別計費，以下合計為本次預扣上限。'),
 'ui.plans_rates_note': ('禮包：費率表說明',
                         '表格列出正文生成的預扣上限；有帶入角色時，另按 1,000 字預扣角色 AI 註記費用。所有模型呼叫均使用 credit，實際扣點依產出結算，不超過各項預扣。'),
 'plans.rates_per_ch': ('credit 禮包頁：正文預扣上限（{n}）', '正文上限（{n} 字）'),
 'plans.rate_est_cell': ('費率表：正文預扣上限（{n}）', '最多 {n} cr'),
 'dialog.ai_fill_cost': ('AI 補完：費用說明', '構想與補完分別使用 credit。補完按所選模型的 2,000 字預扣，依實際產出結算，不超過預扣；失敗退款。'),
 'studio.suggest_note_free': ('工作台：擬提示完成訊息（舊零費用 key）', '已依全局設定與前章摘要擬出提示，可直接編修。'),
 'studio.expand_note_free': ('工作台：補完提示完成訊息（舊零費用 key）', '已依你寫下的方向補完提示，可直接編修。'),
 'studio.character_suggest_note_free': ('工作台：角色設定完成訊息（舊零費用 key）', '已依你寫下的方向補完角色設定，可直接編修。'),
 'studio.prop_suggest_note_free': ('工作台：物件設定完成訊息（舊零費用 key）', '已依你寫下的方向補完物件設定，可直接編修。'),
 'studio.global_suggest_note_free': ('工作台：全局設定完成訊息（舊零費用 key）', '已依你寫下的方向補完全局提示，可直接編修。')}

OLD_TEXTS = {'studio.character_ai_notes_hint': ('工作台：角色 AI 註記說明', '每次成功生成章節後，AI 會評估並補記角色在故事中的變化；你也可以隨時編修。AI 補完提示不會更動這裡。'),
 'dialog.ai_fill_cost': ('AI 補完：費用說明', '補完會使用所選模型並消耗 credit，依實際產出計費。'),
 'studio.character_ai_notes_warning': ('工作台：角色 AI 註記更新失敗', '章節已生成，但角色 AI 註記未能更新；你可以直接手動補記。'),
 'studio.estimate_value': ('工作台：預估扣點數值（{n} 為預估點數）', '≈ {n} credits'),
 'ui.studio_generation_hint': ('創作工作台：生成操作說明', '先整理本章提示，再生成或改寫內文。'),
 'ui.plans_rates_note': ('禮包：費率表說明', '先比較模型費率，再選擇適合你的點數禮包。實際扣點依生成字數計算。'),
 'plans.rates_per_ch': ('credit 禮包頁：費率表－每章約（{n} 為字數）', '每章約（{n} 字）'),
 'plans.rate_est_cell': ('費率表：每章約（{n} 為費用）', '≈ {n} cr'),
 'studio.suggest_note_free': ('工作台：擬提示完成訊息（本次費用為零）', '已依全局設定與前章摘要擬出提示（本次不扣 credit），可直接編修。'),
 'studio.expand_note_free': ('工作台：補完提示完成訊息（本次費用為零）', '已依你寫下的方向補完提示（本次不扣 credit），可直接編修。'),
 'studio.character_suggest_note_free': ('工作台：補完角色設定完成訊息（本次費用為零）', '已依你寫下的方向補完角色設定（本次不扣 credit），可直接編修。'),
 'studio.prop_suggest_note_free': ('工作台：補完物件設定完成訊息（本次費用為零）', '已依你寫下的方向補完物件設定（本次不扣 credit），可直接編修。'),
 'studio.global_suggest_note_free': ('工作台：補完全局提示完成訊息（本次費用為零）', '已依你寫下的方向補完全局提示（本次不扣 credit），可直接編修。')}


def seed_texts(apps, schema_editor):
    rows = apps.get_model("core", "SiteText").objects.using(schema_editor.connection.alias)
    for key, (description, text) in TEXTS.items():
        row, created = rows.get_or_create(key=key, defaults={"description": description, "text": text})
        if created or key not in OLD_TEXTS:
            continue
        old_description, old_text = OLD_TEXTS[key]
        if row.text != old_text:
            continue
        values = {"text": text}
        if row.description == old_description:
            values["description"] = description
        rows.filter(pk=row.pk, text=old_text).update(**values)
    cache.delete("core.site_texts")


class Migration(migrations.Migration):
    dependencies = [("core", "0055_prompt_idea_texts")]
    operations = [migrations.RunPython(seed_texts, migrations.RunPython.noop)]
