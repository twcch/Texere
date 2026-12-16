"""分類年齡限制：閱讀與創作共用，作者及管理員也必須滿 20 歲。"""
from django.core.exceptions import PermissionDenied

# 與 Python 的 str.split() 一樣忽略空白，舊資料或批次匯入也不能略過 18 禁限制。
RESTRICTED_GENRE_NAME_PATTERN = r"^\s*1\s*8\s*禁\s*$"


class AgeRestricted(PermissionDenied):
    """交由統一錯誤入口回傳不含作品資料的 HTML／JSON。"""

    def __init__(self, reason):
        self.reason = reason
        super().__init__("age_restricted")


def meets_age_requirement(user):
    return bool(user and user.is_authenticated and user.is_at_least(20))


def genre_is_restricted(genre):
    return bool(genre and (
        genre.is_age_restricted or "".join(genre.name.split()) == "18禁"
    ))


def age_restriction_reason(user):
    if not user or not user.is_authenticated:
        return "login"
    if not user.birth_date:
        return "birth_date"
    return None if meets_age_requirement(user) else "underage"


def book_access_reason(book, user):
    return age_restriction_reason(user) if genre_is_restricted(book.genre) else None


def enforce_genre_access(genre, user):
    if genre_is_restricted(genre) and (reason := age_restriction_reason(user)):
        raise AgeRestricted(reason)


def enforce_book_access(book, user):
    enforce_genre_access(book.genre, user)
