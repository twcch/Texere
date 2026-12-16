"""對話帶作品討論：新的介面文案，以及那則「帶作品」的系統提示詞。

「AI 對話助手」原本寫著看不到會員的作品——現在看得到了，所以順手改掉；
但只改**還停在預設值**的那一份，營運端自己編過的內容一個字都不動。
"""
from django.core.cache import cache
from django.db import migrations

from core.prompt_defaults import (
    CHAT_ASSISTANT,
    CHAT_BOOK,
    CHAT_TEXT,
    DEFAULT_SYSTEM_PROMPTS,
)

TEXTS = {
    "chat.book_label": ("對話：作品選單的朗讀名稱", "選擇要一起討論的作品"),
    "chat.book_none": ("對話：作品選單的「不帶作品」選項", "不帶作品"),
    "chat.book_empty": ("對話：書櫃還沒有任何作品時的選項", "書櫃還沒有作品"),
    "chat.book_attached": (
        "對話：已帶作品時的說明（{title} 為書名）",
        "AI 看得到《{title}》目前的設定",
    ),
    "chat.book_detached": ("對話：沒有帶作品時的說明", "AI 看不到你的作品"),
    "chat.book_missing": (
        "對話 API：指定的作品不存在或不屬於這個帳號",
        "找不到那本作品，可能已經被刪掉了；請重新選一本。",
    ),
}

# 改版前的助手提示；資料庫裡還是這一份時才換成新的
OLD_CHAT_TEXT = (
    "你是綴章（Texere）站上的寫作助手，陪會員討論創作上的任何事——"
    "構思世界觀與人物、卡住的劇情、取名、潤飾句子、也可以只是閒聊。"
    "用繁體中文、口語而具體地回答；需要長篇時分段寫，需要清單時就條列。"
    "不知道的事直說不知道，不要編造。"
    "你看得到的只有這一則對話裡的往來，看不到會員的作品內容與其他對話；"
    "會員提到某部作品時，請他把需要的段落貼進來。"
)


def apply(apps, schema_editor):
    """套用這次的文案調整；已經存在的 key 不覆寫，後台編過的內容一個字都不動。"""
    SiteText = apps.get_model("core", "SiteText")
    for key, (description, text) in TEXTS.items():
        SiteText.objects.get_or_create(
            key=key, defaults={"description": description, "text": text}
        )

    SystemPrompt = apps.get_model("core", "SystemPrompt")
    name, description, text = DEFAULT_SYSTEM_PROMPTS[CHAT_BOOK]
    # 排序沿用程式碼裡的宣告順序，與 SystemPrompt.sync_defaults() 一致
    order = list(DEFAULT_SYSTEM_PROMPTS).index(CHAT_BOOK) + 1
    SystemPrompt.objects.get_or_create(
        key=CHAT_BOOK,
        defaults={"name": name, "description": description, "text": text, "sort_order": order},
    )
    SystemPrompt.objects.filter(key=CHAT_ASSISTANT, text=OLD_CHAT_TEXT).update(text=CHAT_TEXT)

    cache.delete("core.site_texts")
    cache.delete("core.system_prompts")


def revert(apps, schema_editor):
    """倒退：刪掉這次新增的文案。"""
    apps.get_model("core", "SiteText").objects.filter(key__in=TEXTS).delete()
    SystemPrompt = apps.get_model("core", "SystemPrompt")
    SystemPrompt.objects.filter(key=CHAT_BOOK).delete()
    SystemPrompt.objects.filter(key=CHAT_ASSISTANT, text=CHAT_TEXT).update(text=OLD_CHAT_TEXT)
    cache.delete("core.site_texts")
    cache.delete("core.system_prompts")


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0031_deletable_only_chapter_texts"),
    ]

    operations = [
        migrations.RunPython(apply, revert),
    ]
