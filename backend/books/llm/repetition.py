"""串流輸出的重複迴圈偵測：模型卡住反覆吐同一小段文字時，提早停下來。不依賴 Django。

只看「結尾是否在逐字重複」：最後一段文字等於往前挪一個單位的同長文字，就是週期重複。
短單位（一兩個字到一句話）要連續重複滿 LOOP_MIN_CHARS 字才算；較長的整句或整段要完整重複
LOOP_MIN_REPEATS 次。正常敘事裡「哈哈哈」「不、不、不」這種短暫重複遠低於門檻，
同一段話隔著其他內容再出現一次也不算週期，不會被誤判。
"""

LOOP_MIN_CHARS = 200      # 重複區段至少這麼長才算迴圈
LOOP_MIN_REPEATS = 3      # 較長的單位至少完整重複這麼多次
LOOP_MAX_PERIOD = 400     # 只偵測這個長度以內的重複單位；更長的交給 token 上限
CHECK_EVERY_CHARS = 64    # 每收到這麼多字檢查一次，不必每個片段都掃描
_TAIL_CHARS = LOOP_MAX_PERIOD * LOOP_MIN_REPEATS  # 檢查時需要的最長結尾


def loop_period(text: str) -> int | None:
    """結尾是否卡在迴圈：回傳最短的重複單位長度；沒有就回 None。"""
    length = len(text)
    if length < LOOP_MIN_CHARS:
        return None
    # 能重複的單位，末字必定相同。由近往遠找，仍會先命中最短週期。
    last = length - 1
    start = last - min(LOOP_MAX_PERIOD, length // LOOP_MIN_REPEATS)
    cursor = last
    while (cursor := text.rfind(text[last], start, cursor)) >= 0:
        period = last - cursor
        span = max(LOOP_MIN_CHARS, period * LOOP_MIN_REPEATS)
        if text[length - span + period:] == text[length - span:length - period]:
            return period
    return None


def loop_cut(text: str, period: int) -> int:
    """從結尾往回找到重複開始的位置，回傳要保留的長度：留下重複單位的第一次出現。"""
    index = len(text) - 1
    while index - period >= 0 and text[index] == text[index - period]:
        index -= 1
    return index + 1


def kept_before_loop(text: str, period: int) -> str:
    """迴圈前可以保留的文字；迴圈前沒有任何內容時回空字串，連第一個重複單位也不留。"""
    cut = loop_cut(text, period)
    if not text[:cut - period].strip():
        return ""
    return text[:cut].rstrip()


class RepetitionGuard:
    """邊收串流邊檢查：feed() 偵測到迴圈時回傳重複單位長度，否則回 None。"""

    def __init__(self):
        self._tail = ""
        self._pending = []
        self._unchecked = 0

    def feed(self, delta: str) -> int | None:
        if not delta:
            return None
        self._pending.append(delta[-_TAIL_CHARS:])
        self._unchecked += len(delta)
        if self._unchecked < CHECK_EVERY_CHARS:
            return None
        self._tail = (self._tail + "".join(self._pending))[-_TAIL_CHARS:]
        self._pending.clear()
        self._unchecked = 0
        return loop_period(self._tail)
