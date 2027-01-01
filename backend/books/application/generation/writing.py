"""把模型的輸出接成一章：逐輪串流，未達字數自動續寫，或依節拍分段生成。

一章可能要呼叫模型好幾次（正文、續寫、各分段）。每一輪的字都接在同一份草稿後面、
推進同一個 SSE 串流，並各自留下一筆 AI 呼叫記錄。
"""
import logging
from collections.abc import Callable, Generator
from dataclasses import dataclass
from typing import Any, Protocol

from audit.models import AiCallLog
from core.prompts import CHAPTER_GENERATE_ADULT_REMINDER, system_prompt
from core.streaming import closing_upstream
from core.streaming import sse_event as sse
from finops.budget import record_charge

from ... import services
from ...llm.beats import segment_instruction
from ...llm.repetition import RepetitionGuard, kept_before_loop
from ...utils import count_chars
from .plan import GenerationPlan, WritingBrief

logger = logging.getLogger(__name__)

# 未達字數自動續寫（只用於「重寫本章」，延伸加長不續寫）：模型常在目標篇幅一半左右就自己收尾。
# 串流正常結束且正文不到目標的這個比例時，帶著目前全文請模型接著寫。
CONTINUATION_THRESHOLD = 0.8
# 最多續寫幾輪；每一輪都是一次獨立計入 AI 呼叫記錄的模型呼叫。
CONTINUATION_MAX_ROUNDS = 2
# 某一輪新增不到這麼多字（不算空白）就不再續寫：模型已經寫不出新東西了。
CONTINUATION_MIN_ADDED_CHARS = 200
# 模型認為本章已寫到結束點時的固定回覆；以它開頭的整輪回應丟棄、不推給前端。
CONTINUATION_DONE_SENTINEL = "（本章已完）"
CONTINUATION_PROMPT = (
    "上面是你寫到一半的本章正文（目前約 {written} 字，本章至少 {target} 字）。"
    "請從最後一句之後直接接著寫：不重複已寫的內容、不重新開頭、不用摘要句跳過，"
    "照本章提示把還沒寫到的部分逐步演出，寫到本章的結束點為止；只輸出接續的正文。"
    "如果本章的結束點已經寫到，只回覆「{sentinel}」。"
)
# 哨兵的寬鬆寫法：半形括號或漏掉括號也算。
_SENTINEL_FORMS = (CONTINUATION_DONE_SENTINEL, CONTINUATION_DONE_SENTINEL.strip("（）"))
# 前文停在這些字元上時，續寫的開頭另起一段，段落才不會黏在一起。
_SENTENCE_ENDINGS = "。！？!?…」』”’）)】～—"


def _with_adult_reminder(instruction: str, adult: bool) -> str:
    """18 禁作品的後續呼叫在指令最後再帶一次成人寫法提醒。"""
    if adult:
        instruction += "\n" + system_prompt(CHAPTER_GENERATE_ADULT_REMINDER)
    return instruction


def continuation_instruction(written: int, target: int, *, adult: bool = False) -> str:
    """自動續寫指令。"""
    instruction = CONTINUATION_PROMPT.format(
        written=written, target=target, sentinel=CONTINUATION_DONE_SENTINEL,
    )
    return _with_adult_reminder(instruction, adult)


def adult_segment_instruction(label, segment, *, first: bool, last: bool, adult: bool = False) -> str:
    """節拍分段指令。"""
    return _with_adult_reminder(segment_instruction(label, segment, first=first, last=last), adult)


def _sentinel_state(buffer: str) -> str:
    """續寫回應開頭的判斷：``done`` 是哨兵、``pending`` 還看不出來、``text`` 是正文。"""
    head = buffer.lstrip().replace("(", "（").replace(")", "）")
    if any(head.startswith(form) for form in _SENTINEL_FORMS):
        return "done"
    if any(form.startswith(head) for form in _SENTINEL_FORMS):
        return "pending"
    return "text"


def _continuation_seam(previous: str, head: str) -> str:
    """把續寫回應的開頭接到前文後面；回傳實際要推給前端的第一段文字。

    正文段落以空行分隔：前文已停在換行上就補足成一個空行；前文停在句尾或模型自己
    以換行開頭時另起一段；前文停在句子中間（少見）才直接接上。
    """
    body = head.lstrip()
    stripped = previous.rstrip()
    if not stripped:
        return body
    newlines = previous[len(stripped):].count("\n")
    if newlines:
        return "\n" * max(0, 2 - newlines) + body
    if "\n" in head[: len(head) - len(body)] or stripped[-1] in _SENTENCE_ENDINGS:
        return "\n\n" + body
    return body


class Draft:
    """這一次生成目前收到的正文。"""

    def __init__(self):
        self._pieces: list[str] = []

    def append(self, delta: str) -> None:
        self._pieces.append(delta)

    @property
    def text(self) -> str:
        return "".join(self._pieces)

    @property
    def chars(self) -> int:
        return count_chars(self.text)

    @property
    def received(self) -> bool:
        """模型有沒有回過任何片段；只回空白也算。"""
        return bool(self._pieces)

    def cut_loop(self, period: int) -> int:
        """刪掉重複迴圈，只留迴圈前的內容；回傳刪了幾個字。"""
        received = self.text
        kept = kept_before_loop(received, period)
        self._pieces[:] = [kept] if kept else []
        return count_chars(received) - count_chars(kept)


@dataclass
class Round:
    """一次模型呼叫與它的 AI 記錄；meta 記分段的段號拍號或續寫輪次。"""

    record: Any
    meta: dict
    # 這一輪結束時累計交付的字數；還在進行的那一輪是 None。
    delivered: int | None = None


class CallRounds:
    """本次生成的各輪模型呼叫；進行中的永遠是最後一筆。"""

    def __init__(self, record, meta: dict):
        self._rounds = [Round(record, dict(meta))]

    def __len__(self) -> int:
        return len(self._rounds)

    @property
    def current(self) -> Round:
        return self._rounds[-1]

    def close_current(self, *, written: int, mode: str) -> None:
        """進行中的那一輪先結案；實扣點數等整章結算後再由 settle 回填。"""
        current = self.current
        current.delivered = written
        current.record.finish(meta={
            "mode": mode, **current.meta,
            "round_chars": written - current.meta.get("written_before", 0),
        })

    def open(self, record, meta: dict, *, written: int) -> None:
        self._rounds.append(Round(record, {**meta, "written_before": written}))

    def settle(self, total: int, delivered: int, cost_for_chars: Callable[[int], int], finish) -> None:
        """結案本次所有 AI 記錄：實扣 total 依各輪交付順序分攤，加總恰為 total。

        進行中那一輪交給 ``finish(record, share)``；已先結案的輪次回填分攤到的點數。
        """
        shares, covered = [], 0
        for item in self._rounds:
            end = delivered if item.delivered is None else item.delivered
            capped = min(cost_for_chars(end), total) if end > 0 and total > 0 else 0
            shares.append(max(0, capped - covered))
            covered = max(covered, capped)
        for item, share in zip(self._rounds[:-1], shares):
            record_charge(item.record, share)
            log = getattr(item.record, "log", None)
            if log is None:
                continue
            try:
                AiCallLog.objects.filter(pk=log.pk).update(charged_credits=share)
            except Exception:
                logger.exception("Unable to record continuation round charge")
        finish(self.current.record, shares[-1])


@dataclass(frozen=True)
class RoundResult:
    """一輪串流怎麼收場；兩個欄位都沒有值就是上游正常結束。"""

    # 偵測到重複迴圈時的重複單位長度。
    loop_period: int | None = None
    # 續寫回應以「本章已完」開頭，整輪丟棄。
    declined: bool = False


class RoundStreamer:
    """一輪一輪向模型要字：每一輪的輸出接到草稿後面並推給前端。"""

    def __init__(
        self, plan: GenerationPlan, brief: WritingBrief, draft: Draft, rounds: CallRounds, *,
        open_record: Callable[[str], Any], keep_alive: Callable[[], None],
    ):
        self.plan = plan
        self.brief = brief
        self.draft = draft
        self.rounds = rounds
        self._open_record = open_record
        self._keep_alive = keep_alive
        # 跨輪共用：續寫接在同一份正文後面，迴圈偵測也看整份。
        self._guard = RepetitionGuard()

    def first(self, messages: list[dict] | None = None) -> Generator[str, None, RoundResult]:
        """第一輪；messages 省略時用計畫排好的那一份。"""
        return self._stream(
            self.brief.messages if messages is None else messages, self.rounds.current.record,
            continuation=False,
        )

    def follow_up(
        self, instruction: str, label: str, meta: dict, *, sentinel: bool = True,
    ) -> Generator[str, None, RoundResult]:
        """帶著目前全文與新的指令再呼叫一次模型，新的字接在同一個串流後面。"""
        written_text = self.draft.text
        written = count_chars(written_text)
        self.rounds.close_current(written=written, mode=self.plan.mode.name)
        record = self._open_record(label)
        self.rounds.open(record, meta, written=written)
        return (yield from self._stream([
            *self.brief.messages,
            {"role": "assistant", "content": written_text.strip()},
            {"role": "user", "content": instruction},
        ], record, continuation=True, sentinel=sentinel))

    def _stream(
        self, messages: list[dict], record, *, continuation: bool, sentinel: bool = True,
    ) -> Generator[str, None, RoundResult]:
        """串流一次模型呼叫，逐段推給前端。

        續寫時先緩衝開頭幾個字，確定不是哨兵、也算好與前文的接縫後才開始推送。分段生成的
        後續段沒有哨兵（sentinel=False），只緩衝到第一個非空白字元、算好接縫；整段只回空白時
        什麼都不推。
        """
        upstream = services.stream_chat(
            self.plan.model.openrouter_id, messages, self.plan.config, record=record,
        )
        buffer, deciding = "", continuation
        with closing_upstream(upstream, logger, "chapter"):
            for delta in upstream:
                self._keep_alive()
                if deciding:
                    buffer += delta
                    if sentinel:
                        state = _sentinel_state(buffer)
                    else:
                        state = "text" if buffer.strip() else "pending"
                    if state == "done":
                        return RoundResult(declined=True)
                    if state == "pending":
                        continue
                    deciding = False
                    delta = _continuation_seam(self.draft.text, buffer)
                self.draft.append(delta)
                yield sse({"delta": delta})
                period = self._guard.feed(delta)
                if period:
                    # 卡在重複迴圈：不等上游寫到 token 上限，離開時就會關閉連線。
                    return RoundResult(loop_period=period)
            if deciding and buffer.strip():
                # 整輪只回了哨兵的前半（例如「（本章」）：同樣視為本章已完。
                return RoundResult(declined=True)
            return RoundResult()


@dataclass(frozen=True)
class FollowUpIssue:
    """續寫或後續分段出的狀況：只停掉後面的輪次，先前的正文照常保存。"""

    error: Exception | None = None
    loop_period: int | None = None
    looped_chars: int = 0

    @property
    def label(self) -> str:
        return "llm_error" if self.error is not None else "repetition_loop"


@dataclass(frozen=True)
class WritingOutcome:
    # 第一輪就卡在重複迴圈時的重複單位長度；整次生成照失敗處置。
    loop_period: int | None = None
    issue: FollowUpIssue | None = None


class Writer(Protocol):
    """寫出一章的一種做法；產出推給前端的 SSE 事件，結束時回報收場。"""

    def write(self, stream: RoundStreamer) -> Generator[str, None, WritingOutcome]: ...


class SinglePass:
    """只呼叫一次模型（延伸加長）。"""

    def write(self, stream: RoundStreamer) -> Generator[str, None, WritingOutcome]:
        result = yield from stream.first()
        return WritingOutcome(loop_period=result.loop_period)


class ContinueWhenShort:
    """寫完後篇幅不足就自動續寫（重寫本章）。

    續寫只是加分：續寫那一輪失敗或卡在迴圈時，主回合與先前各輪的正文照常保存。
    """

    def write(self, stream: RoundStreamer) -> Generator[str, None, WritingOutcome]:
        result = yield from stream.first()
        if result.loop_period:
            return WritingOutcome(loop_period=result.loop_period)
        try:
            period = yield from self._continue(stream)
        except services.LlmError as exc:
            return WritingOutcome(issue=FollowUpIssue(error=exc))
        if period:
            looped_chars = stream.draft.cut_loop(period)
            return WritingOutcome(issue=FollowUpIssue(loop_period=period, looped_chars=looped_chars))
        return WritingOutcome()

    def _continue(self, stream: RoundStreamer) -> Generator[str, None, int | None]:
        """每一輪把目前全文當成 assistant 訊息、再接一則續寫指令；回傳迴圈週期（沒有迴圈時為 None）。

        達標、模型回覆「本章已完」或新增太少就停。
        """
        plan, draft = stream.plan, stream.draft
        for round_no in range(1, CONTINUATION_MAX_ROUNDS + 1):
            written = draft.chars
            if not draft.text.strip() or written >= plan.target_chars * CONTINUATION_THRESHOLD:
                return None
            result = yield from stream.follow_up(
                continuation_instruction(written, plan.target_chars, adult=plan.adult),
                f"（自動續寫第 {round_no} 輪）", {"continuation_round": round_no},
            )
            if result.loop_period:
                return result.loop_period
            added = draft.chars - written
            meta = stream.rounds.current.meta
            meta["round_chars"] = added
            if result.declined:
                meta["discarded_sentinel"] = True
                return None
            if added < CONTINUATION_MIN_ADDED_CHARS:
                return None
        return None


class BeatSegments:
    """依對話節拍分段生成，取代未達字數的自動續寫。

    第 1 段把指令接在原 user 訊息最後，失敗或卡在迴圈時照主回合處置。第 2 段起帶著目前
    全文當 assistant 訊息、再接一則指令；寫得少也照樣進下一段，回空白就跳過。後續段失敗或
    卡在迴圈只停掉後面的段，先前的正文照常保存（迴圈切掉重複的部分）。
    """

    def write(self, stream: RoundStreamer) -> Generator[str, None, WritingOutcome]:
        plan, draft, beats = stream.plan, stream.draft, stream.brief.beats
        total = len(beats)
        result = yield from stream.first(self._first_messages(stream))
        if result.loop_period:
            return WritingOutcome(loop_period=result.loop_period)
        for index in range(2, total + 1):
            written = draft.chars
            if not draft.text.strip():
                # 第 1 段回空：照主回合空回應處置，不再往下寫。
                return WritingOutcome()
            instruction = adult_segment_instruction(
                beats.label, beats.segment(index), first=False, last=index == total, adult=plan.adult,
            )
            try:
                result = yield from stream.follow_up(
                    instruction, beats.record_label(index), beats.record_meta(index), sentinel=False,
                )
            except services.LlmError as exc:
                return WritingOutcome(issue=FollowUpIssue(error=exc))
            meta = stream.rounds.current.meta
            meta["round_chars"] = draft.chars - written
            if not meta["round_chars"] and not result.loop_period:
                meta["empty_segment"] = True
            if result.loop_period:
                looped_chars = draft.cut_loop(result.loop_period)
                return WritingOutcome(
                    issue=FollowUpIssue(loop_period=result.loop_period, looped_chars=looped_chars),
                )
        return WritingOutcome()

    @staticmethod
    def _first_messages(stream: RoundStreamer) -> list[dict]:
        beats, messages = stream.brief.beats, stream.brief.messages
        instruction = adult_segment_instruction(
            beats.label, beats.segment(1), first=True, last=len(beats) == 1, adult=stream.plan.adult,
        )
        last = messages[-1]
        return [*messages[:-1], {"role": last["role"], "content": f"{last['content']}\n\n{instruction}"}]


def writer_for(plan: GenerationPlan, brief: WritingBrief) -> Writer:
    """分段時不再跑自動續寫；沒有分段時由寫法決定要不要續寫。"""
    if brief.beats:
        return BeatSegments()
    return ContinueWhenShort() if plan.mode.continues_when_short else SinglePass()
