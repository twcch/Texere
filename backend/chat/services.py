"""對話的提示組裝。

送給模型的是一則 system 訊息加上**這一則對話自己的**往來。跨對話的記憶不存在，
不是因為提示詞叫模型忘記，而是因為這裡根本拿不到別則對話的訊息。

對話帶了作品時，那本書當下的設定接在 system 訊息後面一起送。刻意每次重組而不是
存快照：作者在工作台改完設定，切回對話就是新的，不會拿舊的討論。
"""
from books.services import book_chat_context
from core.prompts import CHAT_ASSISTANT, CHAT_BOOK, system_prompt


def system_message(conversation) -> str:
    """這則對話的 system 訊息：助手的身分，外加（若有）帶進來的那本作品。

    兩段合成一則而不是送兩則 system——有些供應商只認第一則 system 訊息，
    分開送會讓作品設定整個被忽略。
    """
    parts = [system_prompt(CHAT_ASSISTANT)]
    book = conversation.book
    if book is not None:
        parts.append(system_prompt(CHAT_BOOK) + "\n\n" + book_chat_context(book))
    return "\n\n".join(parts)


def chat_messages(conversation, question: str) -> list[dict]:
    """組出這一次要送出的 messages：system ＋ 本對話歷史 ＋ 這一句。

    question 尚未寫進資料庫時傳進來（API 層是先存後叫，所以歷史裡已經有它了，
    這時傳空字串即可），避免同一句話出現兩次。
    """
    messages = [{"role": "system", "content": system_message(conversation)}]
    messages.extend(conversation.build_context())
    if question.strip():
        messages.append({"role": "user", "content": question.strip()})
    return messages
