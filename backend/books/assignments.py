"""角色與物件的出場章節。工作台和作品副本只需要對應編號。"""


def cards_with_assignments(relation):
    """讀取同一作品的一組設定卡及細項，每筆出場關聯僅取兩個外鍵。"""
    cards = list(relation.prefetch_related("prompt_details"))
    if not cards:
        return cards
    by_id = {card.pk: card for card in cards}
    for card in cards:
        card.chapter_ids = set()
    model = relation.model
    owner_id = f"{model._meta.model_name}_id"
    links = model.chapters.through.objects.filter(**{f"{owner_id}__in": by_id.keys()})
    for card_id, chapter_id in links.values_list(owner_id, "chapter_id").iterator():
        by_id[card_id].chapter_ids.add(chapter_id)
    return cards


def assigned_chapter_ids(card):
    """工作台沿用卡片快照，其餘呼叫端仍可直接傳入已預載 chapters 的物件。"""
    ids = getattr(card, "chapter_ids", None)
    return ids if ids is not None else {chapter.pk for chapter in card.chapters.all()}
