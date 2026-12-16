"""依「對話節拍」分段生成：解析本章提示裡的節拍欄位，排出每一段要寫的節拍與字數。

模型一次呼叫只寫得出四千字上下，叫它「接著寫」又常回「本章已完」。把作者寫好的節拍依序
切成幾組、一組一次呼叫，每次只寫那幾拍並在指定的拍結束就停，整章才寫得到目標篇幅。
節拍內容照常由本章提示送出，這裡只用編號分組，不重複貼。
"""
import re
from typing import NamedTuple

# 本章提示細項的欄位名含這兩個字才當成節拍欄位（例如「對話節拍」）。
BEAT_LABEL_KEYWORD = "節拍"
# 觸發分段生成的條件：解析出的節拍至少這麼多拍，且目標字數超過這個值（只用於重寫本章）。
BEAT_SEGMENT_MIN_BEATS = 4
BEAT_SEGMENT_MIN_TARGET_CHARS = 5000
# 段數＝目標字數 ÷ 每段約略字數（四捨五入），限制在最少與最多段之間，且每段至少 2 拍。
BEAT_SEGMENT_CHARS = 3000
BEAT_SEGMENT_MIN_SEGMENTS = 2
BEAT_SEGMENT_MAX_SEGMENTS = 4
BEAT_SEGMENT_MIN_BEATS_PER_SEGMENT = 2

# 每一段的指令。第 1 段接在原本 user 訊息最後；第 2 段起接在「目前全文」的 assistant 訊息後面。
BEAT_SEGMENT_FIRST_HEAD = "先只寫"
BEAT_SEGMENT_NEXT_HEAD = "接著上文最後一句直接寫下去，不重複已寫的內容、不重新開頭，這一輪只寫"
BEAT_SEGMENT_STOP = "寫到第 {end} 拍結束就停，不要寫第 {after} 拍以後的內容，也不要收尾"
BEAT_SEGMENT_LAST_STOP = "寫到本章結束點為止"
BEAT_SEGMENT_INSTRUCTION = (
    "{head}「{label}」第 {start} 到第 {end} 拍，約 {chars} 字：每一拍都依順序逐步演出、寫足台詞與身體描寫，"
    "不用摘要句帶過；{stop}。只輸出正文。"
)

# 行首編號：「1.」「1、」「1．」「1)」「1）」，前面可有空白；編號後緊接數字的（如「1.5 倍」）不算。
_BEAT_NUMBER = re.compile(r"^\s*\d+\s*[.．、)）](?!\d)")


class BeatSegment(NamedTuple):
    """一段要寫的節拍範圍（含頭尾，從 1 起算）與約略字數。"""

    start: int
    end: int
    chars: int


def parse_beats(text: str) -> list[str]:
    """依行首編號切出各拍；編號後的續行歸前一拍，第一個編號前的文字與空行略過。"""
    beats: list[list[str]] = []
    for line in (text or "").splitlines():
        if _BEAT_NUMBER.match(line):
            beats.append([line.strip()])
        elif beats and line.strip():
            beats[-1].append(line.strip())
    return ["\n".join(lines) for lines in beats]


def chapter_beats(details) -> tuple[str, list[str]]:
    """從本章提示細項找出第一個解析得出節拍的節拍欄位；回傳（欄位名, 各拍），沒有時回（"", []）。"""
    for detail in details:
        label = detail.label.strip()
        if BEAT_LABEL_KEYWORD not in label:
            continue
        beats = parse_beats(detail.value)
        if beats:
            return label, beats
    return "", []


def _round_half_up(value: float) -> int:
    return int(value + 0.5)


def segment_plan(beat_count: int, target_chars: int) -> list[BeatSegment]:
    """把節拍依序連續切成幾段：拍數盡量平均、多出來的拍給前面的段；字數依拍數比例取整到百。"""
    count = _round_half_up(target_chars / BEAT_SEGMENT_CHARS)
    count = max(BEAT_SEGMENT_MIN_SEGMENTS, min(BEAT_SEGMENT_MAX_SEGMENTS, count))
    count = min(count, beat_count // BEAT_SEGMENT_MIN_BEATS_PER_SEGMENT)
    if count < 1:
        return []
    base, extra = divmod(beat_count, count)
    plan, start = [], 1
    for index in range(count):
        size = base + (1 if index < extra else 0)
        chars = _round_half_up(target_chars * size / beat_count / 100) * 100
        plan.append(BeatSegment(start, start + size - 1, chars))
        start += size
    return plan


def beat_segment_plan(details, mode: str, target_chars: int) -> tuple[str, list[BeatSegment]] | None:
    """符合分段生成條件時回傳（節拍欄位名, 各段）；不符合（延伸加長、拍數不足、目標太小）回 None。"""
    if mode != "rewrite" or target_chars <= BEAT_SEGMENT_MIN_TARGET_CHARS:
        return None
    label, beats = chapter_beats(details)
    if len(beats) < BEAT_SEGMENT_MIN_BEATS:
        return None
    plan = segment_plan(len(beats), target_chars)
    return (label, plan) if len(plan) >= BEAT_SEGMENT_MIN_SEGMENTS else None


def segment_instruction(label: str, segment: BeatSegment, *, first: bool, last: bool) -> str:
    """某一段的寫作指令：只寫這幾拍、約多少字；非最後一段寫到該段最後一拍就停。"""
    stop = BEAT_SEGMENT_LAST_STOP if last else BEAT_SEGMENT_STOP.format(end=segment.end, after=segment.end + 1)
    return BEAT_SEGMENT_INSTRUCTION.format(
        head=BEAT_SEGMENT_FIRST_HEAD if first else BEAT_SEGMENT_NEXT_HEAD,
        label=label, start=segment.start, end=segment.end, chars=segment.chars, stop=stop,
    )
