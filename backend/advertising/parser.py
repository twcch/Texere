"""只擷取官方 AdSense 程式碼中的欄位，前台另以固定模板產生廣告。"""

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import TypedDict

from django.core.exceptions import ValidationError

_CLIENT_RE = re.compile(r"ca-pub-[0-9]{16}")
_LOADER_RE = re.compile(
    r"https://pagead2\.googlesyndication\.com/pagead/js/adsbygoogle\.js"
    r"\?client=(ca-pub-[0-9]{16})"
)
_PUSH_RE = re.compile(
    r"\(\s*adsbygoogle\s*=\s*window\s*\.\s*adsbygoogle\s*\|\|\s*"
    r"\[\s*\]\s*\)\s*\.\s*push\s*\(\s*\{\s*\}\s*\)\s*;"
)
_ATTRIBUTE_SYNTAX = (
    r"(?:\s+[^\s/>=]+(?:\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s'\"=<>`]+))?)*"
)
_REQUIRED_UNIT_ATTRIBUTES = {"class", "style", "data-ad-client", "data-ad-slot"}
# 廣告單元可以另外帶的屬性與允許的值；順序就是交給前台模板的順序。
_OPTIONAL_UNIT_ATTRIBUTES = {
    "data-ad-format": r"auto|horizontal|rectangle|vertical|fluid|autorelaxed",
    "data-full-width-responsive": r"true|false",
    "data-ad-layout": r"[a-z][a-z0-9-]{0,63}",
    "data-ad-layout-key": r"[A-Za-z0-9_+\-]{1,200}",
}
# 允許的 CSS 屬性：(值的格式, 不合格時的訊息)；順序就是輸出的順序。
_STYLE_PROPERTIES = {
    "display": (r"block|inline-block", "廣告 display 只能使用 block 或 inline-block。"),
    "width": (r"[1-9][0-9]*px", "廣告寬高必須使用大於零的整數像素，例如 300px。"),
    "height": (r"[1-9][0-9]*px", "廣告寬高必須使用大於零的整數像素，例如 300px。"),
    "text-align": (r"center", "廣告 text-align 只能使用 center。"),
}


class AdUnit(TypedDict):
    """從官方廣告單元代碼擷取出來、可以安全交給模板的欄位。"""

    client: str
    ad_slot: str
    attributes: list[tuple[str, str]]
    style: str


def _invalid(message):
    raise ValidationError(message, code="invalid_adsense_code")


@dataclass
class _Element:
    tag: str
    attributes: dict[str, str | None]
    content: list[str] = field(default_factory=list)


class _CodeParser(HTMLParser):
    """不修補錯誤 HTML，也不接受巢狀元素或註解中的額外結構。"""

    def __init__(self, source):
        super().__init__(convert_charrefs=False)
        self.source = source
        self.line_offsets = [0]
        self.line_offsets.extend(match.end() for match in re.finditer("\n", source))
        self.elements = []
        self.current = None
        self.cursor = 0

    def _offset(self):
        line, column = self.getpos()
        return self.line_offsets[line - 1] + column

    def _consume(self, raw):
        if self._offset() != self.cursor or not self.source.startswith(raw, self.cursor):
            _invalid("AdSense 程式碼包含無法辨識的 HTML 內容。")
        self.cursor += len(raw)

    def _attributes(self, attributes):
        result = {}
        for name, value in attributes:
            name = name.lower()
            if name in result:
                _invalid("AdSense 程式碼不可包含重複屬性。")
            result[name] = value
        return result

    def _element(self, tag, attributes):
        if self.current is not None:
            _invalid("AdSense 程式碼不可包含巢狀元素。")
        if tag not in {"script", "ins", "meta"}:
            _invalid("只接受官方 AdSense 的 script、ins 或網站驗證 meta 標籤。")
        raw = self.get_starttag_text()
        if not re.fullmatch(
            rf"<{tag}{_ATTRIBUTE_SYNTAX}\s*/?>", raw, flags=re.IGNORECASE
        ):
            _invalid("AdSense 程式碼的 HTML 屬性格式不完整。")
        self._consume(raw)
        return _Element(tag, self._attributes(attributes))

    def handle_starttag(self, tag, attrs):
        element = self._element(tag, attrs)
        if tag == "meta":
            self.elements.append(element)
        else:
            self.current = element

    def handle_startendtag(self, tag, attrs):
        element = self._element(tag, attrs)
        if tag != "meta":
            _invalid("AdSense 的 script 與 ins 標籤必須完整閉合。")
        self.elements.append(element)

    def handle_endtag(self, tag):
        if self.current is None or self.current.tag != tag:
            _invalid("AdSense 程式碼的標籤未正確配對。")
        end = self.source.find(">", self._offset())
        raw = self.source[self._offset():end + 1]
        if not re.fullmatch(rf"</{tag}\s*>", raw, flags=re.IGNORECASE):
            _invalid("AdSense 程式碼的結尾標籤格式不正確。")
        self._consume(raw)
        self.elements.append(self.current)
        self.current = None

    def handle_data(self, data):
        self._consume(data)
        if self.current is not None and self.current.tag == "script":
            self.current.content.append(data)
        elif data.strip():
            _invalid("AdSense 程式碼不可夾帶文字或其他內容。")

    def handle_comment(self, data):
        if self.current is not None:
            _invalid("AdSense 註解只能放在廣告標籤之外。")
        if "--" in data or not self.source.startswith(f"<!--{data}-->", self._offset()):
            _invalid("AdSense 程式碼的 HTML 註解未正確閉合。")
        self._consume(f"<!--{data}-->")

    def handle_entityref(self, name):
        _invalid("AdSense 程式碼不可夾帶 HTML 字元參照。")

    def handle_charref(self, name):
        _invalid("AdSense 程式碼不可夾帶 HTML 字元參照。")

    def handle_decl(self, decl):
        _invalid("AdSense 程式碼不可包含 HTML 宣告。")

    def unknown_decl(self, data):
        _invalid("AdSense 程式碼不可包含 HTML 宣告。")

    def handle_pi(self, data):
        _invalid("AdSense 程式碼不可包含處理指令。")


def _parse(code):
    if code is None:
        code = ""
    if not isinstance(code, str):
        _invalid("請貼上 AdSense 提供的 HTML 程式碼。")
    source = code.strip()
    if not source:
        return []
    parser = _CodeParser(source)
    try:
        parser.feed(source)
        parser.close()
    except (ValueError, AssertionError) as exc:
        raise ValidationError(
            "AdSense 程式碼的 HTML 格式不完整。", code="invalid_adsense_code"
        ) from exc
    if parser.current is not None:
        _invalid("AdSense 的 script 與 ins 標籤必須完整閉合。")
    if parser.cursor != len(source):
        _invalid("AdSense 程式碼包含未完整辨識的 HTML 內容。")
    if not parser.elements:
        _invalid("請貼上完整的官方 AdSense 程式碼。")
    return parser.elements


def _publisher_id(value):
    if value is None or not _CLIENT_RE.fullmatch(value):
        _invalid("AdSense 發布商 ID 必須是 ca-pub- 加上 16 位數字。")
    return value


def _loader_client(element):
    attrs = element.attributes
    if set(attrs) != {"async", "src", "crossorigin"}:
        _invalid("AdSense 載入程式只能包含 async、src 與 crossorigin 屬性。")
    if attrs["async"] not in {None, "", "async"} or attrs["crossorigin"] != "anonymous":
        _invalid("AdSense 載入程式必須使用 async 與 crossorigin=anonymous。")
    match = _LOADER_RE.fullmatch(attrs["src"] or "")
    if match is None:
        _invalid("只接受 Google 官方 HTTPS AdSense 載入網址與發布商 ID。")
    if "".join(element.content).strip():
        _invalid("AdSense 外部載入標籤不可夾帶 JavaScript。")
    return match.group(1)


def _ad_slot(value):
    if value is None or not re.fullmatch(r"[0-9]+", value):
        _invalid("AdSense 廣告單元 ID 必須只包含數字。")
    return value


def _style(value, ad_format=None):
    if value is None:
        _invalid("AdSense 廣告單元必須包含官方的 style 屬性。")
    properties = {}
    for declaration in value.strip().removesuffix(";").split(";"):
        name, separator, css_value = declaration.partition(":")
        name, css_value = name.strip().lower(), css_value.strip().lower()
        if not separator or name not in _STYLE_PROPERTIES:
            _invalid("廣告樣式只接受 display、固定像素寬高與 text-align:center。")
        if name in properties:
            _invalid("廣告樣式不可包含重複的 CSS 屬性。")
        pattern, message = _STYLE_PROPERTIES[name]
        if not re.fullmatch(pattern, css_value):
            _invalid(message)
        properties[name] = css_value
    if "display" not in properties:
        _invalid("廣告樣式必須指定 display:block 或 display:inline-block。")
    fluid_height = ad_format == "fluid" and "height" in properties and "width" not in properties
    if ("width" in properties) != ("height" in properties) and not fluid_height:
        _invalid("固定尺寸廣告必須同時指定 width 與 height。")
    return ";".join(
        f"{name}:{properties[name]}" for name in _STYLE_PROPERTIES if name in properties
    )


def _unit_attributes(elements):
    """整份代碼只能有一個 ins 廣告單元；回傳它的屬性。"""
    units = [element for element in elements if element.tag == "ins"]
    if len(units) != 1 or any(element.tag == "meta" for element in elements):
        _invalid("廣告程式碼必須只包含一個 ins 廣告單元。")
    attrs = units[0].attributes
    allowed = _REQUIRED_UNIT_ATTRIBUTES | set(_OPTIONAL_UNIT_ATTRIBUTES)
    if not _REQUIRED_UNIT_ATTRIBUTES.issubset(attrs) or set(attrs) - allowed:
        _invalid("廣告單元缺少必要屬性，或含有不支援的 HTML 屬性。")
    if attrs["class"] is None or attrs["class"].strip() != "adsbygoogle":
        _invalid("廣告單元的 class 必須是 adsbygoogle。")
    return attrs


def _optional_attributes(attrs):
    validated = []
    for name, pattern in _OPTIONAL_UNIT_ATTRIBUTES.items():
        if name not in attrs:
            continue
        value = attrs[name]
        if value is None or not re.fullmatch(pattern, value):
            _invalid(f"AdSense 的 {name} 屬性值格式不正確。")
        validated.append((name, value))
    return validated


def _loader_publisher(elements):
    """script 只能是一段官方 push 初始化，外加至多一個載入標籤；回傳載入標籤的發布商 ID 或 None。"""
    loaders = []
    pushes = 0
    for element in elements:
        if element.tag != "script":
            continue
        if "src" in element.attributes:
            loaders.append(_loader_client(element))
        elif element.attributes or not _PUSH_RE.fullmatch("".join(element.content).strip()):
            _invalid("廣告初始化只接受官方的 adsbygoogle.push({}) 程式碼。")
        else:
            pushes += 1
    if len(loaders) > 1 or pushes != 1:
        _invalid("每個廣告單元只能有一段初始化程式，且最多一個載入標籤。")
    return loaders[0] if loaders else None


def parse_site_code(code):
    """驗證單一官方載入標籤或 meta，回傳發布商 ID；空白回傳空字串。"""
    elements = _parse(code)
    if not elements:
        return ""
    if len(elements) != 1:
        _invalid("網站驗證程式碼只接受一個 AdSense 載入標籤或 meta 標籤。")
    element = elements[0]
    if element.tag == "script":
        return _loader_client(element)
    if element.tag != "meta" or set(element.attributes) != {"name", "content"}:
        _invalid("請貼上官方 AdSense 載入程式或 google-adsense-account meta。")
    if element.attributes["name"] != "google-adsense-account":
        _invalid("網站驗證 meta 的 name 必須是 google-adsense-account。")
    return _publisher_id(element.attributes["content"])


def parse_unit_code(code) -> AdUnit | None:
    """擷取單一廣告欄位；空白回傳 None，絕不回傳原始 HTML 或 JavaScript。"""
    elements = _parse(code)
    if not elements:
        return None
    attrs = _unit_attributes(elements)
    client = _publisher_id(attrs["data-ad-client"])
    slot = _ad_slot(attrs["data-ad-slot"])
    attributes = _optional_attributes(attrs)
    loader = _loader_publisher(elements)
    if loader is not None and loader != client:
        _invalid("AdSense 載入程式與廣告單元的發布商 ID 必須一致。")
    return {
        "client": client, "ad_slot": slot, "attributes": attributes,
        "style": _style(attrs["style"], attrs.get("data-ad-format")),
    }
