"""第一層生成調整：單章預設 8,000 字、提高輸出 token 上限，並更新仍為舊預設的 18 禁提示詞。

營運端已改寫的提示詞一個字都不動。單章字數一律調到 8,000；token 上限只在仍是舊預設 8,192 時提高。
"""
from django.core.cache import cache
from django.db import migrations, models

NEW_CHAPTER_CHARS = 8000
OLD_MAX_TOKENS = 8192
NEW_MAX_TOKENS = 16384

OLD_GENERATE_ADULT = (
    "你是一位中文長篇成人小說代筆作家，讀者是已驗證年齡的成年人。"
    "依據作者提供的全局設定與本章提示撰寫指定章節。\n"
    "寫法：\n"
    "1. 以場景演出取代敘述交代：時間連續推進，按本章提示的順序逐步演出，不用「接下來」「過了一會兒」之類的摘要句跳過過程。\n"
    "2. 以對話推進：命令、回應、試探、拒絕、求饒與稱謂的改變，都寫成角色實際說出口的台詞，不用「他要我……」帶過。\n"
    "3. 段落寫法：段落多以一句台詞開頭，台詞之後把動作、身體感受與內心反應寫完整，可以是一整段長描寫；"
    "不要為了多放台詞把每段都寫成一兩句。\n"
    "4. 章節有性愛場面時，它就是本章的重心：放慢節奏，依動作順序逐步演出（前戲、進入、節奏與姿勢變化、高潮、事後），每個階段都要有台詞，也要有具體充分的身體描寫，篇幅應佔全章一半以上，不要幾段就帶過。\n"
    "5. 寫到本章結束點就收尾，不用大段事後獨白或回顧填補篇幅。\n"
    "6. 所有涉及性的角色一律為成年人，不得描寫、暗示或鋪陳任何未成年人的性內容；"
    "也不得描寫人與動物的性行為。\n"
    "7. 不要逐字抄錄設定與提示裡的句子，用自己的話寫成小說；"
    "全文只用繁體中文，不夾雜英文字母。\n"
    "只輸出小說內文，不要任何前言、標題、註解或後記；"
    "段落之間以空行分隔。"
)
OLD_GENERATE_ADULT_REMINDER = (
    "寫法提醒：以對話推進場景，命令、回應與稱謂都寫成說出口的台詞；"
    "台詞之後把動作與身體反應寫完整，不必刻意縮短段落。"
    "本章若有性愛場面，要依階段放慢、逐步演出，篇幅明顯多於事前與事後，不得幾段帶過；"
    "寫到本章結束點就收尾，不用事後獨白湊字數。"
)
OLD_FILL_ADULT = (
    "這是一部 18 禁成人小說，正文以對話推進場景、性愛場面寫得完整細膩。"
    "補完時另外遵守：\n"
    "1. 全局設定：「文風與節奏」要寫出以台詞帶動的寫法（台詞開段，之後把動作、身體反應與心理寫完整），並寫明性愛場面要放慢、寫足、篇幅佔大宗；"
    "不要要求「段落短」或「避免感官描寫」，也不要寫成「內心獨白可較長」這類偏敘述的要求。"
    "「禁則」要包含「所有涉及性的角色一律為成年人」。\n"
    "2. 角色：「說話方式」要具體寫出台詞風格——常用稱謂與自稱、句子長短、口頭禪、情緒起伏與情動時怎麼說話，附一兩句示範台詞；"
    "即使角色服從、寡言，也要寫出他會怎麼回話，不要寫「無對白需求」「以沉默為主」。"
    "涉及性的角色年齡一律成年。\n"
    "3. 章節：一章只排一到兩個場景；"
    "要有「對話節拍」欄位（誰說了什麼要求→對方怎麼回話→身體與內心怎麼反應），約 8 到 12 拍，其中至少一半落在性愛過程裡，把前戲、進入、節奏或姿勢變化、高潮、事後拆開；"
    "要有「性描寫要點」欄位，寫明本章性愛的階段、姿勢、要細寫的身體反應，以及篇幅比重（性愛過程佔全章一半以上）；"
    "「本章結束點」寫清楚停在哪裡，結束點之後不再延伸。\n"
    "4. 不得描寫、暗示或鋪陳未成年人的性內容，也不得安排人與動物的性行為。\n"
    "5. 全部用繁體中文，不夾雜英文單字。"
)


def apply_layer1(apps, schema_editor):
    from core.prompt_defaults import (
        CHAPTER_EXPAND,
        CHAPTER_EXPAND_ADULT,
        CHAPTER_GENERATE_ADULT,
        CHAPTER_GENERATE_ADULT_REMINDER,
        DEFAULT_SYSTEM_PROMPTS,
        PROMPT_FILL_ADULT,
    )

    alias = schema_editor.connection.alias
    config = apps.get_model("core", "SiteConfiguration").objects.using(alias)
    config.update(default_chapter_chars=NEW_CHAPTER_CHARS)
    config.filter(llm_max_tokens=OLD_MAX_TOKENS).update(llm_max_tokens=NEW_MAX_TOKENS)

    prompts = apps.get_model("core", "SystemPrompt").objects.using(alias)
    replacements = {
        CHAPTER_GENERATE_ADULT: OLD_GENERATE_ADULT,
        CHAPTER_GENERATE_ADULT_REMINDER: OLD_GENERATE_ADULT_REMINDER,
        PROMPT_FILL_ADULT: OLD_FILL_ADULT,
    }
    for key, old_text in replacements.items():
        name, description, text = DEFAULT_SYSTEM_PROMPTS[key]
        row = prompts.filter(key=key).first()
        if row is None:
            prompts.create(
                key=key, name=name, description=description, text=text,
                sort_order=list(DEFAULT_SYSTEM_PROMPTS).index(key) + 1,
            )
            continue
        updates = {"name": name, "description": description}
        if row.text == old_text:
            updates["text"] = text
        prompts.filter(pk=row.pk).update(**updates)

    name, description, text = DEFAULT_SYSTEM_PROMPTS[CHAPTER_EXPAND_ADULT]
    neighbour = prompts.filter(key=CHAPTER_EXPAND).values_list("sort_order", flat=True).first() or 0
    prompts.get_or_create(
        key=CHAPTER_EXPAND_ADULT,
        defaults={"name": name, "description": description, "text": text, "sort_order": neighbour},
    )
    cache.delete("core.system_prompts")
    cache.delete("core.site_configuration")


class Migration(migrations.Migration):
    dependencies = [("core", "0086_adult_reminder_and_fill_prompts")]
    operations = [
        migrations.AlterField(
            model_name="siteconfiguration",
            name="default_chapter_chars",
            field=models.PositiveIntegerField(
                default=8000,
                help_text="用於畫面上的費用預估（實際仍依生成字數計費）。",
                verbose_name="預估單章字數",
            ),
        ),
        migrations.AlterField(
            model_name="siteconfiguration",
            name="llm_max_tokens",
            field=models.PositiveIntegerField(
                default=16384,
                help_text="傳給模型的 max_tokens，避免單次生成失控。單章目標 8,000 字時需要高於舊預設 8,192。",
                verbose_name="單章生成 token 上限",
            ),
        ),
        migrations.RunPython(apply_layer1, migrations.RunPython.noop),
    ]
