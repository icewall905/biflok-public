"""Deterministic PII mapping for models on external endpoints (HG-08).
Port of Dr. Bot's ``piiMapping`` (``8xffD9FYKSuV4FQF``): names, matrix ids, emails, phones
and birthdates become stable ``[PERSON_n]`` / ``[CONTACT_n]`` / ``[DATE_n]`` placeholders
before text reaches a non-local model endpoint, and are restored in the reply. Placeholders
match the export vocabulary; existing tokens pass through untouched (idempotent apply).
"""
from __future__ import annotations
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
import json
import os
import re
from typing import Any
from .. import model_settings
NAME, CONTACT, DATE = "PERSON", "CONTACT", "DATE"
_CATEGORIES = ("PERSON", "LOCATION", "DATE", "MEDICATION", "PROVIDER", "ORG", "CONTACT")
TOKEN_RE = re.compile(r"\[(?:" + "|".join(_CATEGORIES) + r")_\d+\]")
_TOKEN_SPLIT_RE = re.compile("(" + TOKEN_RE.pattern + ")")
NAMES_ENV = "BIFLOK_PII_NAMES"


def extra_names() -> tuple[str, ...]:
    """Names to mask that no health record holds, from the deployment's comma-separated list."""
    return tuple(name.strip() for name in os.environ.get(NAMES_ENV, "").split(",") if name.strip())


_TITLES = frozenset("dr mr mrs ms prof mx rev sir madam doctor læge".split())
_STOP = frozenset(("admin assistant bot coach dinner evening health healthhub hale lunch morning partner person profile routine snack team test today tomorrow user yesterday "
    "january february march april may june july august september october november december jan feb mar apr jun jul aug sep sept oct nov dec "
    "dr mr mrs ms prof mx sir madam rev and the for with from this that they she he you your our are was were will can but not all any one two new old good bad day week month year time home work data note name email phone address dear hello hi thanks regards cheers").split())
_MATRIX_RE = re.compile(r"(?<![\w@])@[\w._=\-/]+:[\w.-]+(?::\d+)?")
_EMAIL_RE = re.compile(r"(?<![\w.+-])[\w%+-]+(?:\.[\w%+-]+)*@(?:[^\W_](?:[\w-]*[^\W_])?\.)+[^\W\d_]{2,}")
_INTL_PHONE_RE = re.compile(r"(?<![\w+])(?:\+|00)\d{1,3}(?:[ .-]?\(?\d{1,4}\)?){2,4}(?!\d)")
# A bare 8-digit Danish number only counts after a phone word ("tlf 12 34 56 78"), with one
# consistent separator. Without that gate, heart rates, weight series, dates and times
# ("hr 61 63 60 58", "22.12.26 08.30") were hidden from the model.
_DK_PHONE_RE = re.compile(
    r"(?i:\b(?:tlf|telefon|telephone|phone|tel|mobil|mobile|mob|cell|ring|call|sms|nummer|number|nr)\b)"
    r"\.?:?(?:\s+[^\s\d]{1,12}){0,4}?\s*:?\s*"
    r"(?<!\d)(\d{8}|\d{2}([ .-])\d{2}\2\d{2}\2\d{2}|\d{4} \d{4})(?![\d.,:-]\d)")
# CPR number: ddmmyy-nnnn with a real day and month (the hyphen is required).
_CPR_RE = re.compile(r"(?<![\d-])(?:0[1-9]|[12]\d|3[01])(?:0[1-9]|1[0-2])\d{2}-\d{4}(?![\d-])"
)
_CPR_WORD_RE = re.compile(r"(?i:\bcpr\b)\D{0,4}((?:0[1-9]|[12]\d|3[01])(?:0[1-9]|1[0-2])\d{6})(?!\d)")
_BIRTH_CONTEXT_RE = re.compile(
    r"(?i)\b(?:birth\s*date|birthdate|date\s+of\s+birth|dob|born|fødselsdato|født|"
    r"birthday|fødselsdag)\b\s*(?:is|was|:|=|on|den|d\.)?\s*"
    r"(\d{4}[-/.]\d{1,2}[-/.]\d{1,2}|\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4}|"
    r"\d{1,2}\.?\s*(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|maj|"
    r"jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|okt(?:ober)?|"
    r"nov(?:ember)?|dec(?:ember)?)[a-z]*\.?\s*,?\s*\d{4})")
_NAME_INTRO_RE = re.compile(
    r"(?i:my name is|my name's|jeg hedder|mit navn er)\s+"
    r"((?:(?i:dr|mr|mrs|ms|prof|mx)\.?\s+)?[A-ZÆØÅ][A-Za-zÆØÅæøå'’-]+(?:\s+[A-ZÆØÅ][A-Za-zÆØÅæøå'’-]+)?)")
_TITLE_NAME_RE = re.compile(
    r"(?<!\w)(?i:(?:mr|mrs|ms|prof|mx|dr|doctor|læge))\.?\s+([A-ZÆØÅ][A-Za-zÆØÅæøå'’-]+(?:\s+[A-ZÆØÅ][A-Za-zÆØÅæøå'’-]+)?)")
_ROW_RE = re.compile(r"\[([A-Z]+)_(\d+)\]")
def _digits(value: str) -> int:
    return sum(ch.isdigit() for ch in value)
def _clean_word(value: str) -> str:
    return value.strip(".,;:").casefold()
def _add_name(mapping: "PiiMapping", raw: Any) -> None:
    value = str(raw or "").strip()
    if len(value) < 2 or value.isdigit():
        return
    parts = value.split()
    while parts and _clean_word(parts[0]) in _TITLES:
        parts = parts[1:]
    if not parts or (len(parts) == 1 and (len(_clean_word(parts[0])) < 3
                                         or _clean_word(parts[0]) in _STOP)):
        return
    if all(_clean_word(part) in _STOP for part in parts):
        return
    mapping.add(NAME, value)
    for part in parts:
        clean = part.strip(".,;:")
        if (len(clean) >= 3 and not clean.isdigit() and _clean_word(clean) not in _STOP
                and _clean_word(clean) not in _TITLES):
            mapping.add(NAME, part)
@dataclass
class PiiMapping:
    """Bidirectional ``[CATEGORY_n] -> original`` map, export-compatible as ``{token: value}``."""
    _values: dict[str, str] = field(default_factory=dict)
    _tokens: dict[tuple[str, str], str] = field(default_factory=dict)
    _counts: dict[str, int] = field(default_factory=dict)
    _pattern: re.Pattern[str] | None = field(default=None, repr=False, compare=False)
    _lookup: dict[str, str] = field(default_factory=dict, repr=False, compare=False)
    def __len__(self) -> int:
        return len(self._values)
    def to_dict(self) -> dict[str, str]:
        return dict(self._values)
    @classmethod
    def from_dict(cls, values: Mapping[str, Any] | None) -> "PiiMapping":
        mapping = cls()
        for token, original in dict(values or {}).items():
            found = _ROW_RE.fullmatch(str(token))
            if found is None or not isinstance(original, str) or not original:
                continue
            category, number = found.group(1), int(found.group(2))
            key = (category, original.casefold() if category != DATE else original)
            if key in mapping._tokens:
                continue
            mapping._values[str(token)] = original
            mapping._tokens[key] = str(token)
            mapping._counts[category] = max(mapping._counts.get(category, 0), number)
        return mapping
    def add(self, category: str, value: str) -> str:
        value = str(value)
        if not value:
            return ""
        key = (category, value.casefold() if category != DATE else value)
        if existing := self._tokens.get(key):
            return existing
        number = self._counts.get(category, 0) + 1
        token = f"[{category}_{number}]"
        while token in self._values:
            number += 1
            token = f"[{category}_{number}]"
        self._counts[category] = number
        self._tokens[key] = token
        self._values[token] = value
        self._pattern, self._lookup = None, {}
        return token
    def discover(self, text: str) -> None:
        if not isinstance(text, str) or not text:
            return
        for name in extra_names():
            if re.search(rf"(?<![\w]){re.escape(name)}(?![\w])", text, re.IGNORECASE):
                _add_name(self, name)
        occupied: list[tuple[int, int]] = []
        def take(regex: re.Pattern[str], category: str, group: int = 0, check=None) -> None:
            for match in regex.finditer(text):
                start, end = match.span(group)
                if start < 0 or any(start < e and end > s for s, e in occupied):
                    continue
                value = match.group(group)
                if check is not None and not check(value):
                    continue
                self.add(category, value)
                occupied.append((start, end))
        take(_MATRIX_RE, CONTACT)
        take(_EMAIL_RE, CONTACT)
        take(_INTL_PHONE_RE, CONTACT, check=lambda v: 8 <= _digits(v) <= 15)
        take(_DK_PHONE_RE, CONTACT, group=1, check=lambda v: _digits(v) == 8)
        take(_CPR_RE, CONTACT)
        take(_CPR_WORD_RE, CONTACT, group=1)
        take(_BIRTH_CONTEXT_RE, DATE, group=1)
        take(_NAME_INTRO_RE, NAME, group=1)
        for match in _NAME_INTRO_RE.finditer(text):
            _add_name(self, match.group(1))
        for match in _TITLE_NAME_RE.finditer(text):
            _add_name(self, match.group(0))
    def _compile(self) -> re.Pattern[str] | None:
        if self._pattern is None and self._values:
            entries = sorted(self._values.items(), key=lambda item: (-len(item[1]), item[1]))
            text = "|".join(re.escape(original) for _, original in entries)
            self._pattern = re.compile(rf"(?<![\w])(?:{text})(?![\w])", re.IGNORECASE)
            self._lookup = {}
            for token, original in entries:
                self._lookup.setdefault(original.casefold(), token)
        return self._pattern
    def _replace(self, text: str) -> str:
        self.discover(text)
        pattern = self._compile()
        if pattern is None or not text:
            return text
        return pattern.sub(lambda m: self._lookup.get(m.group(0).casefold(), m.group(0)), text)
    def apply(self, text: str) -> str:
        """Replace PII with placeholders; existing tokens are never double-mapped."""
        if not isinstance(text, str) or not text:
            return text
        for match in TOKEN_RE.finditer(text):
            if match.group(0) not in self._values and (found := _ROW_RE.fullmatch(match.group(0))):
                category, number = found.group(1), int(found.group(2))
                self._counts[category] = max(self._counts.get(category, 0), number)
        parts = _TOKEN_SPLIT_RE.split(text)
        return "".join(part if index % 2 else self._replace(part)
                       for index, part in enumerate(parts))
    def restore(self, text: str) -> str:
        """Replace known placeholders with their original values; unknown tokens stay."""
        if not isinstance(text, str) or not text or not self._values:
            return text
        return TOKEN_RE.sub(lambda m: self._values.get(m.group(0), m.group(0)), text)
    def restore_stream(self, chunks: Iterable[str]) -> Iterator[str]:
        restorer = StreamRestorer(self)
        for chunk in chunks:
            if out := restorer.feed(chunk):
                yield out
        if tail := restorer.flush():
            yield tail
class StreamRestorer:
    """Placeholder-safe restore across chunks that may split a token mid-way."""
    def __init__(self, mapping: PiiMapping) -> None:
        self.mapping, self._buffer = mapping, ""
    def _drain(self, final: bool) -> str:
        buffer, self._buffer = self._buffer, ""
        if not buffer:
            return ""
        if final or not self.mapping._values:
            return self.mapping.restore(buffer)
        if (index := buffer.rfind("[")) >= 0:
            tail = buffer[index:]
            if any(token != tail and token.startswith(tail) for token in self.mapping._values):
                self._buffer = tail
                return self.mapping.restore(buffer[:index])
        return self.mapping.restore(buffer)
    def feed(self, chunk: str) -> str:
        self._buffer += chunk
        return self._drain(False)
    def flush(self) -> str:
        return self._drain(True)
def names_from_blocks(blocks: Any) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    """Collect display names, contacts and birthdates from HealthHub context blocks."""
    buckets: dict[str, list[str]] = {NAME: [], CONTACT: [], DATE: []}
    seen: set[tuple[str, str]] = set()
    def recall(category: str, value: Any) -> None:
        if isinstance(value, str) and (text := value.strip()):
            key = (category, text.casefold() if category != DATE else text)
            if key not in seen:
                seen.add(key)
                buckets[category].append(text)
    def walk(value: Any, depth: int = 0) -> None:
        if depth > 8:
            return
        if isinstance(value, Mapping):
            for key, item in value.items():
                low = str(key).lower()
                if low in {"display_name", "full_name"}:
                    recall(NAME, item)
                elif low in {"matrix_user_id", "email", "phone", "phone_number"}:
                    recall(CONTACT, item)
                elif low in {"birthdate", "birth_date", "birthday"}:
                    recall(DATE, item)
                walk(item, depth + 1)
        elif isinstance(value, list):
            for item in value:
                walk(item, depth + 1)
    walk(blocks)
    return tuple(buckets[NAME]), tuple(buckets[CONTACT]), tuple(buckets[DATE])
def mapping_from_context(blocks: Any = None, *, names: Iterable[Any] = (),
                         birthdates: Iterable[Any] = (), text: str | None = None) -> PiiMapping:
    """Build a mapping from context blocks, caller names and optional seed text."""
    mapping = PiiMapping()
    block_names, block_contacts, block_dates = names_from_blocks(blocks)
    for name in names:
        _add_name(mapping, name.get("display_name") or name.get("name")
                  if isinstance(name, Mapping) else name)
    for name in block_names:
        _add_name(mapping, name)
    for value in block_contacts:
        mapping.add(CONTACT, value)
    for value in (*block_dates, *birthdates):
        mapping.add(DATE, str(value))
    if isinstance(text, str) and text:
        mapping.discover(text)
    return mapping
async def household_names(engine: Any) -> tuple[str, ...]:
    """Read enabled people's display names; errors fall back to ()."""
    if engine is None or not hasattr(engine, "connect"):
        return ()
    try:
        from sqlalchemy import text
        async with engine.connect() as connection:
            rows = await connection.execute(text("SELECT display_name FROM people WHERE enabled"))
            return tuple(str(row[0]) for row in rows if row[0])
    except Exception:
        return ()
def is_external_backend(backend: Any) -> bool:
    return backend is None or not model_settings.is_local_endpoint(str(getattr(backend, "url", backend)))
def requires_mapping(settings: Any) -> bool:
    """True if any endpoint the call may reach is external (unknown counts as external)."""
    if settings is None:
        return True
    backends = [b for b in (getattr(settings, "primary", None), getattr(settings, "fallback", None))
                if b is not None]
    return not backends or any(is_external_backend(b) for b in backends)
def _map_part(part: Any, mapping: PiiMapping) -> Any:
    if isinstance(part, str):
        return mapping.apply(part)
    if isinstance(part, Mapping):
        copy = dict(part)
        for key in ("text", "content"):
            if isinstance(copy.get(key), str):
                copy[key] = mapping.apply(copy[key])
        return copy
    return part
def _walk_strings(value: Any, fn: Any) -> Any:
    if isinstance(value, str):
        return fn(value)
    if isinstance(value, list):
        return [_walk_strings(item, fn) for item in value]
    if isinstance(value, dict):
        return {key: _walk_strings(item, fn) for key, item in value.items()}
    return value
def _arguments(arguments: Any, mapping: PiiMapping, restore: bool) -> Any:
    if not isinstance(arguments, str) or not arguments:
        return arguments
    fn = mapping.restore if restore else mapping.apply
    try:
        parsed = json.loads(arguments)
    except (TypeError, ValueError):
        return fn(arguments)
    return json.dumps(_walk_strings(parsed, fn), ensure_ascii=False)
def _map_tool_call(call: Any, mapping: PiiMapping, restore: bool = False) -> Any:
    if not isinstance(call, Mapping):
        return call
    copy = dict(call)
    if isinstance(function := copy.get("function"), Mapping):
        fn = dict(function)
        if "arguments" in fn:
            fn["arguments"] = _arguments(fn.get("arguments"), mapping, restore)
        copy["function"] = fn
    return copy
def map_messages(messages: Sequence[Any], mapping: PiiMapping) -> list[Any]:
    """Map model-bound text fields in a chat message list without mutating it."""
    out: list[Any] = []
    for message in messages:
        if not isinstance(message, Mapping):
            out.append(message)
            continue
        copy = dict(message)
        content = copy.get("content")
        if isinstance(content, str):
            copy["content"] = mapping.apply(content)
        elif isinstance(content, list):
            copy["content"] = [_map_part(part, mapping) for part in content]
        if isinstance(copy.get("tool_calls"), list):
            copy["tool_calls"] = [_map_tool_call(c, mapping) for c in copy["tool_calls"]]
        out.append(copy)
    return out
def map_payload(payload: Mapping[str, Any], mapping: PiiMapping) -> dict[str, Any]:
    out = dict(payload)
    if isinstance(messages := out.get("messages"), list):
        out["messages"] = map_messages(messages, mapping)
    return out
def restore_completion(data: Any, mapping: PiiMapping) -> Any:
    """Restore placeholder text in an OpenAI-compatible non-stream completion object."""
    if not isinstance(data, Mapping):
        return data
    out = dict(data)
    if not isinstance(choices := out.get("choices"), list):
        return out
    restored: list[Any] = []
    for choice in choices:
        if not isinstance(choice, Mapping):
            restored.append(choice)
            continue
        item = dict(choice)
        if isinstance(message := item.get("message"), Mapping):
            msg = dict(message)
            if isinstance(msg.get("content"), str):
                msg["content"] = mapping.restore(msg["content"])
            if isinstance(msg.get("tool_calls"), list):
                msg["tool_calls"] = [_map_tool_call(c, mapping, True) for c in msg["tool_calls"]]
            item["message"] = msg
        if isinstance(item.get("text"), str):
            item["text"] = mapping.restore(item["text"])
        restored.append(item)
    out["choices"] = restored
    return out
class _MappedClient:
    """httpx client proxy mapping only external ``/chat/completions`` calls (per URL)."""
    def __init__(self, inner: Any, mapping: PiiMapping) -> None:
        self._inner, self._mapping = inner, mapping
    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)
    def build_request(self, *args: Any, **kwargs: Any) -> Any:
        return self._inner.build_request(*args, **kwargs)
    def _prepare(self, request: Any) -> tuple[Any, bool]:
        url = str(request.url)
        if (request.method != "POST" or not request.url.path.rstrip("/").endswith("/chat/completions")
                or model_settings.is_local_endpoint(url)):
            return request, False
        try:
            payload = json.loads(request.content)
        except (TypeError, ValueError):
            return request, False
        if not isinstance(payload, Mapping) or not isinstance(payload.get("messages"), list):
            return request, False
        body = json.dumps(map_payload(payload, self._mapping), ensure_ascii=False).encode("utf-8")
        headers = {k: v for k, v in request.headers.items() if k.lower() != "content-length"}
        new_request = self._inner.build_request(
            request.method, request.url, headers=headers, content=body)
        new_request.extensions = dict(request.extensions)
        return new_request, True
    async def send(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        new_request, mapped = self._prepare(request)
        response = await self._inner.send(new_request, *args, **kwargs)
        if not mapped:
            return response
        if kwargs.get("stream"):
            return response
        try:
            data = json.loads(response.content)
        except (TypeError, ValueError):
            return response
        restored = restore_completion(data, self._mapping)
        if restored == data:
            return response
        body = json.dumps(restored, ensure_ascii=False).encode("utf-8")
        headers = response.headers.copy()
        headers.pop("content-length", None)
        headers.pop("content-encoding", None)
        return type(response)(
            response.status_code, headers=headers, content=body, request=new_request)
def wrap_client(client: Any, mapping: PiiMapping) -> Any:
    """Return a client proxy that maps external model requests and restores replies."""
    return _MappedClient(client, mapping)
def restore_model_text(raw: Any, mapping: PiiMapping) -> Any:
    """Restore reply text; JSON replies are restored structurally to keep escaping valid."""
    if not isinstance(raw, str):
        return raw
    if raw.lstrip()[:1] in ("{", "["):
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            return mapping.restore(raw)
        restored = _walk_strings(parsed, mapping.restore)
        return json.dumps(restored, ensure_ascii=False) if restored != parsed else raw
    return mapping.restore(raw)
def mapped_model_call(call_model: Any, mapping: PiiMapping, settings: Any, saved: Any = None) -> Any:
    """Wrap a ``call_model(role, messages) -> str`` seam (notes, photos)."""
    async def call(role: str, messages: Sequence[Any]) -> Any:
        selected = model_settings.endpoint_for_role(role, settings, saved)
        if selected is not None and not is_external_backend(selected[0]):
            return await call_model(role, messages)
        raw = await call_model(role, map_messages(messages, mapping))
        return restore_model_text(raw, mapping)
    return call
