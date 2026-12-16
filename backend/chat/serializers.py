"""對話 API 的輸出格式；欄位修改須同步檢查前端及契約測試。"""


def conversation_json(conversation) -> dict:
    """一則對話在 API 裡的形狀（不含訊息）。"""
    return {
        "id": conversation.pk,
        "title": conversation.display_title,
        "model_id": conversation.model_id,
        # 書名一併回：歷史清單要標出這則對話在聊哪本，不必為此再查一次
        "book_id": conversation.book_id,
        "book_title": conversation.book.title if conversation.book_id else "",
        "updated_at": conversation.updated_at.isoformat(),
    }


def message_json(message) -> dict:
    """一則發言在 API 裡的形狀。模型名稱與實扣點數要一起給，畫面上要標在氣泡底下。"""
    return {
        "id": message.pk,
        "role": message.role,
        "content": message.content,
        "model": message.model_name,
        "cost": message.charged_credits,
    }


def model_json(model) -> dict:
    """模型選單的一個選項：名稱、廠商、一句話說明與費率。"""
    return {
        "id": model.pk,
        "name": model.name,
        "vendor": model.vendor,
        "description": model.description,
        "rate": model.rate_per_kchars,
    }


