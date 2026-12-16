"""模型輸出的純文字合約與容錯解析，不依賴 HTTP 或 Django。"""
import json
import logging
import re

from .contracts import LlmError

logger = logging.getLogger(__name__)


MAX_CHARACTER_AI_NOTE_UPDATE_CHARS = 2_000
CHARACTER_AI_NOTE_ERROR = "模型沒有回傳可用的角色 AI 註記格式，請稍後再試。"

# 輸出上限與 books.utils 的儲存合約一致。
MAX_FILL_FIELDS = 40
MAX_FILL_LABEL_CHARS = 40
MAX_FILL_VALUE_CHARS = 2_000
MAX_FILL_NAMING_CHARS = 100
EMPTY_FILL_ERROR = "模型沒有回傳可用的欄位內容，請再試一次。"
NAMING_KEYS = ("title", "name", "summary")

# 結構修補仍失敗時，只救回已完整收到的欄位與補充文字。
FIELD_PATTERN = re.compile(
    r'\{\s*"label"\s*:\s*"((?:[^"\\]|\\.)*)"\s*,\s*"value"\s*:\s*"((?:[^"\\]|\\.)*)"\s*\}'
)
SUPPLEMENT_PATTERN = re.compile(r'"supplement"\s*:\s*"((?:[^"\\]|\\.)*)"')


def _unescape(value: str) -> str:
    """把 regex 撈到的 JSON 字串內容還原（\n、\" 這些）。"""
    try:
        return json.loads(f'"{value}"')
    except ValueError:
        return value


def repair_json(text: str) -> str:
    """修掉模型偶爾打錯的結構符號。字串**內容**一個字都不動。

    實際遇過的故障：內容全對，結尾卻多打一個 `]`（`…"}]], "supplement": ""}`），
    strict json.loads 整份報廢。這裡逐字元掃過去，只動括號與逗號：

    - 與目前開括號對不上的 `]` `}` 直接丟掉
    - 字串沒收尾就補上引號
    - `}` `]` 前面多餘的逗號去掉
    - 被截斷時，沒關的括號依序補回來
    """
    out, stack = [], []
    in_string = escaped = False
    for char in text:
        if in_string:
            out.append(char)
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char in "[{":
            stack.append(char)
        elif char in "]}":
            if not stack or stack[-1] != ("[" if char == "]" else "{"):
                continue        # 對不上的收尾括號：丟掉
            stack.pop()
            # 此處確定不在字串內，才能移除結構上的尾逗號。
            # 全文 regex 會誤改作者寫在 value 裡的「,]」與「,}」。
            previous = len(out) - 1
            while previous >= 0 and out[previous].isspace():
                previous -= 1
            if previous >= 0 and out[previous] == ",":
                del out[previous:]
        out.append(char)
    repaired = "".join(out)
    if in_string:
        if escaped:
            repaired += "\\"  # 末尾的反斜線本身也被截斷時，保留為字面字元。
        repaired += '"'
    # 截斷時常見的懸空尾巴：`"key":` 或結尾逗號
    repaired = re.sub(r',?\s*"(?:[^"\\]|\\.)*"\s*:\s*$', "", repaired.rstrip())
    repaired = re.sub(r",\s*$", "", repaired.rstrip())
    for opener in reversed(stack):
        repaired += "]" if opener == "[" else "}"
    return repaired


def _load_character_ai_note_payload(raw: str) -> tuple[dict, str]:
    """容錯讀取角色 AI 註記 JSON，回傳 payload 與實際使用的修補層級。"""
    text = strip_code_fence(str(raw or ""))
    start, end = text.find("{"), text.rfind("}")
    from_brace = text[start:] if start >= 0 else text
    trimmed = text[start:end + 1] if 0 <= start < end else text
    candidates = (
        (text, ""),
        (trimmed, "trimmed"),
        (repair_json(from_brace), "repaired"),
        (repair_json(trimmed), "repaired"),
    )
    tried = set()
    for candidate, mode in candidates:
        if not candidate or candidate in tried:
            continue
        tried.add(candidate)
        try:
            payload = json.loads(candidate)
        except (ValueError, TypeError):
            continue
        if isinstance(payload, dict):
            return payload, mode
    raise LlmError(CHARACTER_AI_NOTE_ERROR)


def _note_character_id(value) -> int | None:
    """只接受正整數及十進位字串，不能把小數截成另一位角色的編號。"""
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return None
    if isinstance(value, str) and not value.strip().isdecimal():
        return None
    try:
        character_id = int(value)
    except ValueError:
        # Python 對過長的十進位字串設有限制；錯誤項不能中斷其他有效增量。
        return None
    return character_id if character_id > 0 else None


def parse_character_ai_note_updates(raw: str, allowed_ids, record=None) -> dict[int, str]:
    """解析模型提出的角色註記增量，僅保留呼叫端允許的角色。

    合約是 ``{"updates": [{"character_id": 1, "note": "…"}]}``。空陣列是
    合法的「本章沒有新事實」；未知角色、空 note 與重複 id 直接忽略。模型偶爾把
    updates 回成 ``{"1": "…"}`` 時也接受，其他形狀則視為不可用回應。
    """
    payload, repair = _load_character_ai_note_payload(raw)
    if repair:
        logger.warning("character AI notes JSON needed repair (%s)", repair)
        if record is not None:
            record.response_received(meta={"json_repair": repair})

    allowed = {
        character_id for value in allowed_ids
        if (character_id := _note_character_id(value)) is not None
    }

    raw_updates = payload.get("updates")
    if isinstance(raw_updates, list):
        entries = raw_updates
    elif isinstance(raw_updates, dict):
        # 小幅容錯：模型把陣列誤寫成 character_id -> note 的物件時仍可救回。
        entries = [
            {"character_id": character_id, "note": note}
            for character_id, note in raw_updates.items()
        ]
    else:
        raise LlmError(CHARACTER_AI_NOTE_ERROR)

    updates = {}
    for item in entries:
        if not isinstance(item, dict):
            continue
        character_id = _note_character_id(item.get("character_id"))
        if character_id not in allowed or character_id in updates:
            continue
        note = item.get("note")
        if not isinstance(note, str):
            continue
        note = note.strip()[:MAX_CHARACTER_AI_NOTE_UPDATE_CHARS]
        if note:
            updates[character_id] = note
    return updates


def _salvage_fill(text: str) -> dict | None:
    """連修補都救不回來時，直接把 label／value 一對一對撈出來。

    JSON 從中間斷掉也還有用：斷點之前完整的欄位全都保得住。
    """
    rows = [
        {"label": _unescape(label), "value": _unescape(value)}
        for label, value in FIELD_PATTERN.findall(text)
    ]
    if not rows:
        return None
    supplement = SUPPLEMENT_PATTERN.search(text)
    return {
        "fields": rows,
        "supplement": _unescape(supplement.group(1)) if supplement else "",
    }


def load_prompt_fill(raw: str) -> tuple[dict, str]:
    """把模型回的東西讀成 dict，並回報用了哪一層才讀得出來。

    三層，一層比一層寬鬆——內容都生出來了，不該因為一個括號就整份丟掉重來
    （那一次呼叫的供應商費用是真的付掉了）。
    """
    text = strip_code_fence(raw)
    try:
        payload = json.loads(text)
        if isinstance(payload, dict):
            return payload, ""
    except (ValueError, TypeError):
        pass

    # 模型偶爾在 JSON 前後多寫幾句話：先試只取最外層的大括號區間。
    # 但被截斷的回應沒有收尾的 }，裁到最後一個 } 會把寫到一半的欄位整個砍掉——
    # 所以「只去掉開頭贅字」的版本要單獨留一個候選，且排在裁切版前面修補。
    start, end = text.find("{"), text.rfind("}")
    from_brace = text[start:] if start >= 0 else text
    trimmed = text[start:end + 1] if 0 <= start < end else text

    candidates = (
        (trimmed, "trimmed"),                  # 前後有贅字，本體是完整的
        (repair_json(from_brace), "repaired"),  # 括號打錯或被截斷
        (repair_json(trimmed), "repaired"),     # 前後有贅字、本體又打錯
    )
    for candidate, mode in candidates:
        try:
            payload = json.loads(candidate)
        except (ValueError, TypeError):
            continue
        if isinstance(payload, dict):
            return payload, mode

    salvaged = _salvage_fill(text)
    if salvaged is not None:
        return salvaged, "salvaged"
    raise LlmError(EMPTY_FILL_ERROR, text_key="errors.llm_empty_fields")


def parse_prompt_fill(raw: str, record=None) -> tuple[list[dict], str, dict]:
    """讀出模型整理好的欄位、補充內容，以及（有請它命名時的）章名／角色名等。

    欄位由模型自己決定——留、改名、合併、刪掉、多加幾個都可以，
    所以這裡不再對齊回作者原本那組，只負責把形狀收乾淨：
    去掉空白欄位、去重、限制數量與長度。真的什麼都沒有才當成失敗。

    JSON 壞掉時會逐層放寬（見 load_prompt_fill），用到哪一層會記進 AI 記錄鏈，
    方便回頭看某顆模型是不是常吐壞格式。
    """
    payload, repair = load_prompt_fill(raw)
    if repair:
        logger.warning("prompt fill JSON needed repair (%s)", repair)
        if record is not None:
            record.response_received(meta={"json_repair": repair})

    def text_value(value):
        # optional 欄位的 JSON null 代表沒有輸出，不能變成會覆寫作者原稿的「None」。
        return "" if value is None else str(value)

    raw_fields = payload.get("fields")
    given = []
    if isinstance(raw_fields, list):
        for item in raw_fields:
            if isinstance(item, dict):
                given.append((text_value(item.get("label", "")).strip(), text_value(item.get("value", ""))))
    elif isinstance(raw_fields, dict):   # 模型偶爾回成物件，一併接受
        given.extend((text_value(k).strip(), text_value(v)) for k, v in raw_fields.items())

    rows, seen = [], set()
    for label, value in given[:MAX_FILL_FIELDS]:
        value = value.strip()
        if not value:
            continue           # 沒有內容的欄位不必留
        if label and label in seen:
            continue           # 同名欄位只留第一個，免得畫面上出現兩列一樣的
        seen.add(label)
        rows.append({
            "label": label[:MAX_FILL_LABEL_CHARS],
            "value": value[:MAX_FILL_VALUE_CHARS],
        })

    supplement = text_value(payload.get("supplement", "")).strip()
    extras = {
        key: text_value(payload.get(key, "")).strip()[:MAX_FILL_NAMING_CHARS]
        for key in NAMING_KEYS
        if text_value(payload.get(key, "")).strip()
    }
    if not rows and not supplement and not extras:
        # 整份空的：與其把作者原本寫的東西清空，不如當作這次失敗並退款
        raise LlmError(EMPTY_FILL_ERROR, text_key="errors.llm_empty_fields")
    return rows, supplement, extras


def strip_code_fence(text: str) -> str:
    """模型有時會把 markdown 包在 ``` 圍欄裡，拆掉才不會連圍欄一起寫進提示。"""
    lines = text.strip().splitlines()
    if len(lines) >= 2 and lines[0].startswith("```") and lines[-1].strip() == "```":
        return "\n".join(lines[1:-1]).strip()
    return text.strip()
