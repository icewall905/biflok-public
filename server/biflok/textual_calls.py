"""Read tool calls a model wrote as text, and keep that markup out of anything spoken.

Some chat templates (Qwen's XML form, Hermes' JSON form) emit a tool call as text when the
server's parser misses it. Taken as the answer, ``<tool_call><function=ha.find>…`` would
be read aloud or delivered as a notification. These helpers turn such text back into
calls, and strip whatever is left so it never reaches a person.
"""

import json
import re

OPEN = ("<tool_call>", "<function=")
BLOCK = re.compile(r"<tool_call>(?P<body>.*?)(?:</tool_call>|$)", re.DOTALL)
BARE_FUNCTION = re.compile(r"<function=[^>]*>.*?(?:</function>|$)", re.DOTALL)
FUNCTION = re.compile(r"<function=(?P<name>[^>\s]+)\s*>(?P<body>.*?)(?:</function>|$)", re.DOTALL)
PARAMETER = re.compile(r"<parameter=(?P<name>[^>\s]+)\s*>(?P<value>.*?)(?:</parameter>|(?=<parameter=)|$)", re.DOTALL)


def has_markup(text: str) -> bool:
    return any(marker in text for marker in OPEN)


def _value(raw: str):
    raw = raw.strip()
    try:
        return json.loads(raw)
    except ValueError:
        return raw


def _call(body: str) -> tuple[str, dict] | None:
    body = body.strip()
    if match := FUNCTION.search(body):
        arguments = {item["name"]: _value(item["value"]) for item in PARAMETER.finditer(match["body"])}
        return match["name"].strip(), arguments
    try:
        data = json.loads(body)
    except ValueError:
        return None
    if isinstance(data, dict) and isinstance(data.get("name"), str):
        arguments = data.get("arguments", data.get("parameters", {}))
        if isinstance(arguments, str):
            arguments = _value(arguments)
        return data["name"], arguments if isinstance(arguments, dict) else {}
    return None


def strip(text: str) -> str:
    """The text with every tool-call block, closed or not, removed."""
    cleaned = BARE_FUNCTION.sub("", BLOCK.sub("", text))
    cleaned = re.sub(r"</?(?:tool_call|function|parameter)[^>]*>", "", cleaned)
    return re.sub(r"[ \t]+\n", "\n", cleaned).strip()


def parse(text: str) -> tuple[str, list[tuple[str, str]]]:
    """Split text into what may be said and the calls (name, JSON arguments) inside it."""
    if not has_markup(text):
        return text, []
    found = []
    for block in BLOCK.finditer(text):
        if call := _call(block["body"]):
            found.append(call)
    if not found:
        for match in FUNCTION.finditer(text):
            if call := _call(match.group(0)):
                found.append(call)
    return strip(text), [(name, json.dumps(arguments, ensure_ascii=False)) for name, arguments in found]


class StreamFilter:
    """Pass streamed text through, holding back anything that may open a tool call.

    ``feed`` returns what is safe to emit now; ``finish`` returns the rest and the markup
    that was held back, for :func:`parse`.
    """

    def __init__(self) -> None:
        self.pending = ""
        self.markup = ""

    def feed(self, part: str) -> str:
        if self.markup:
            self.markup += part
            return ""
        text = self.pending + part
        self.pending = ""
        for marker in OPEN:
            if (at := text.find(marker)) != -1:
                self.markup = text[at:]
                return text[:at]
        # Hold back a tail that could still grow into a marker: "<tool" or "<func".
        at = text.rfind("<")
        if at != -1 and any(marker.startswith(text[at:]) for marker in OPEN):
            self.pending = text[at:]
            return text[:at]
        return text

    def finish(self) -> tuple[str, str]:
        rest, self.pending = self.pending, ""
        markup, self.markup = self.markup, ""
        return rest, markup
