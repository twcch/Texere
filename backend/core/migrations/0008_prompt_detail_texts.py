"""提示詞編輯區改成「細項 + 補充內容」後需要的文案。

原本標著「全局提示」「本章提示」「詳細設定」的三個輸入框，現在只放細項之外的補充內容，
標籤跟著改；只改仍是舊預設值的那幾列，後台自行改過的不動。
"""
from django.core.cache import cache
from django.db import migrations


NEW_TEXTS = {
    "studio.details_title": (
        "工作台：提示詞細項區標題",
        "細項",
    ),
    "studio.details_hint": (
        "工作台：提示詞細項說明",
        "一行一件事，寫進提示時會轉成「- 欄位: 內容」。留白的欄位不會送出，要問哪些欄位可在後台的「提示詞預設欄位」調整。",
    ),
    "studio.detail_label_ph": (
        "工作台：自訂欄位名提示文字",
        "欄位",
    ),
    "studio.detail_value_ph": (
        "工作台：細項內容提示文字",
        "內容",
    ),
    "studio.add_detail": (
        "工作台：新增細項按鈕",
        "＋ 新增一列",
    ),
    "studio.remove_detail": (
        "工作台：刪除該列按鈕（滑鼠提示）",
        "刪除這一列",
    ),
    "studio.supplement_title": (
        "工作台：補充內容區標題",
        "補充內容",
    ),
}

OLD_LABELS = {
    "studio.global_prompt_label": (
        "工作台：全局提示欄位",
        "全局提示 · 影響所有章節",
    ),
    "studio.chapter_prompt_label": (
        "工作台：本章提示欄位",
        "本章提示",
    ),
    "studio.character_profile": (
        "工作台：角色詳細設定欄位",
        "詳細設定 · 接在全局提示之後送出",
    ),
}

NEW_LABELS = {
    "studio.global_prompt_label": (
        "工作台：全局提示補充內容欄位",
        "補充內容 · 細項之外要交代的話",
    ),
    "studio.chapter_prompt_label": (
        "工作台：本章提示補充內容欄位",
        "補充內容 · 細項之外要交代的話",
    ),
    "studio.character_profile": (
        "工作台：角色詳細設定補充內容欄位",
        "補充內容 · 細項之外要交代的話",
    ),
}


def add_detail_texts(apps, schema_editor):
    """套用這次的文案調整；已經存在的 key 不覆寫，後台編過的內容一個字都不動。"""
    SiteText = apps.get_model("core", "SiteText")
    for key, (description, text) in NEW_TEXTS.items():
        SiteText.objects.get_or_create(
            key=key, defaults={"description": description, "text": text},
        )
    for key, (description, text) in NEW_LABELS.items():
        old_description, old_text = OLD_LABELS[key]
        SiteText.objects.filter(key=key, text=old_text).update(
            description=description, text=text,
        )
    cache.delete("core.site_texts")


def remove_detail_texts(apps, schema_editor):
    """倒退：刪掉這次新增的文案。"""
    SiteText = apps.get_model("core", "SiteText")
    SiteText.objects.filter(key__in=NEW_TEXTS).delete()
    for key, (description, text) in OLD_LABELS.items():
        new_description, new_text = NEW_LABELS[key]
        SiteText.objects.filter(key=key, text=new_text).update(
            description=description, text=text,
        )
    cache.delete("core.site_texts")


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0007_nav_plans_label"),
    ]

    operations = [
        migrations.RunPython(add_detail_texts, remove_detail_texts),
    ]
