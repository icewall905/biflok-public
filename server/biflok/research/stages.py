"""Typed stages of one deep-research report, with a small model/budget helper."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import logging
import re
from time import monotonic
from typing import Any, Callable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from ..hive import prompts as hive_prompts
from ..llm import ModelError, answer, deadline_in
from ..tools import browser as browser_tools
from ..tools import web_fetch as web_fetch_tool
from ..tools import web_search as web_search_tool
from . import search_settings
from . import depth as depth_module
from .depth import MAX_QUERIES, MAX_SUB_QUESTIONS, Preset

LOGGER = logging.getLogger("biflok.research.stages")
FAN_OUT = 4
MAX_QUOTE_CHARS = 500
MIN_FETCHED_CHARS = 500
BROWSER_FALLBACK_CHARS = 500
CITATION = re.compile(r"\[(\d+)\]")
SENTENCE_END = re.compile(r"[.!?]")


class BudgetExhausted(Exception):
    """The report hit its model-call or time cap."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass
class ResearchBudget:
    queries: int
    sources_fetched: int
    sources_used: int
    model_calls_cap: int
    seconds_cap: float
    started: float = field(default_factory=monotonic)
    model_calls: int = 0
    tool_calls: int = 0
    partial: bool = False

    @classmethod
    def from_preset(cls, preset: Preset) -> "ResearchBudget":
        return cls(
            queries=preset.queries,
            sources_fetched=preset.sources_fetched,
            sources_used=preset.sources_used,
            model_calls_cap=preset.model_calls,
            seconds_cap=preset.seconds,
        )

    def elapsed(self) -> float:
        return max(0.0, monotonic() - self.started)

    def remaining_seconds(self) -> float:
        return max(0.0, self.seconds_cap - self.elapsed())

    def model_left(self) -> bool:
        return self.model_calls < self.model_calls_cap and self.remaining_seconds() > 0

    def require_model(self) -> None:
        if self.model_calls >= self.model_calls_cap:
            self.partial = True
            raise BudgetExhausted("model_calls")
        if self.remaining_seconds() <= 0:
            self.partial = True
            raise BudgetExhausted("time")
        self.model_calls += 1

    def spend_tool(self) -> None:
        self.tool_calls += 1


@dataclass(frozen=True)
class Plan:
    sub_questions: list[str]
    queries: list[str]


@dataclass(frozen=True)
class Fetched:
    url: str
    title: str
    text: str


@dataclass(frozen=True)
class Note:
    claim: str
    quote: str


@dataclass(frozen=True)
class SourceNote:
    url: str
    title: str
    fetched_at: datetime
    notes: list[Note]
    n: int | None = None


@dataclass(frozen=True)
class Claim:
    text: str
    sources: list[int]


@dataclass(frozen=True)
class Draft:
    body_md: str
    claims: list[Claim]


@dataclass(frozen=True)
class Verified:
    body_md: str
    dropped: int


def normalize_url(url: str) -> str:
    """Normalise a URL for dedup: lower scheme/host, no www., utm_* or trailing slash."""
    raw = str(url or "").strip()
    try:
        parts = urlsplit(raw)
    except ValueError:
        return raw
    scheme = parts.scheme.casefold()
    host = (parts.hostname or "").casefold()
    if host.startswith("www."):
        host = host[4:]
    if not scheme or not host:
        return raw
    port = parts.port
    if port is not None and not (
        (scheme == "http" and port == 80) or (scheme == "https" and port == 443)
    ):
        netloc = f"{host}:{port}"
    else:
        netloc = host
    path = parts.path.rstrip("/")
    query = urlencode([
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if not key.casefold().startswith("utm_")
    ], doseq=True)
    return urlunsplit((scheme, netloc, path, query, ""))


def normalize_space(text: str) -> str:
    return " ".join(str(text or "").split())


def parse_json_text(text: str) -> Any:
    """Parse model JSON, accepting a fenced block or prose around the JSON value."""
    raw = str(text or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```[A-Za-z0-9_-]*\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw)
    try:
        return json.loads(raw)
    except ValueError:
        pass
    for opener, closer in (("{", "}"), ("[", "]")):
        start, end = raw.find(opener), raw.rfind(closer)
        if start != -1 and end > start:
            try:
                return json.loads(raw[start:end + 1])
            except ValueError:
                continue
    raise ValueError("Model reply was not valid JSON")


async def _prompt(state, key: str) -> str:
    return await hive_prompts.get(key, getattr(state, "db", None))


def attempt_seconds(max_tokens: int) -> float:
    """One research attempt's wait: the voice timeout (12 s live) cut every 20-source draft.

    Report 4 sent a 10k-token prompt for a draft of up to 7600 tokens; each attempt ended
    at 12 s or 9 s with nothing written. Research runs in the background, so an attempt may
    take about as long as its output needs (the report's own deadline still applies).
    """
    return 30.0 + max_tokens / 50


async def model_json(
    state,
    budget: ResearchBudget,
    messages: list[dict[str, str]],
    *,
    expect: type | None = None,
    validate: Callable[[Any], Any] | None = None,
    max_tokens: int = 1600,
) -> Any:
    """One logical model call with JSON parsing and one retry on malformed output."""
    last_error: Exception | None = None
    for _attempt in range(2):
        budget.require_model()
        try:
            reply = await answer(
                state.client,
                state.settings,
                messages,
                lambda _role, _started, _outcome: None,
                max_tokens=max_tokens,
                timeout=attempt_seconds(max_tokens),
                response_format={"type": "json_object"},
                thinking=False,
                deadline=deadline_in(budget.remaining_seconds()),
            )
            parsed = parse_json_text(reply)
            if expect is not None and not isinstance(parsed, expect):
                raise ValueError(f"Expected JSON {expect.__name__}")
            if validate is not None:
                parsed = validate(parsed)
            return parsed
        except BudgetExhausted:
            raise
        except ModelError as error:
            if budget.remaining_seconds() <= 0:
                budget.partial = True
                raise BudgetExhausted("time") from error
            last_error = error
        except ValueError as error:
            last_error = error
    if isinstance(last_error, ModelError):
        raise last_error
    raise ModelError("invalid_json")


def _string_list(value: Any, cap: int) -> list[str]:
    if not isinstance(value, list):
        return []
    items: list[str] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str):
            continue
        cleaned = " ".join(item.split())
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            items.append(cleaned)
        if len(items) >= cap:
            break
    return items


async def plan(
    state, report: dict, budget: ResearchBudget, preset: Preset | None = None,
) -> Plan:
    preset = preset or depth_module.preset(report["depth"])
    template = await _prompt(state, "research.plan")
    n = MAX_SUB_QUESTIONS
    q = min(MAX_QUERIES, preset.queries)
    prompt = template.replace("{n}", str(n)).replace("{q}", str(q))
    messages = [
        {"role": "system", "content": prompt},
        {"role": "user", "content": f"Question: {report['question']}"},
    ]

    def validate(data: Any) -> Plan:
        queries = _string_list(data.get("queries"), cap=q)
        if not queries:
            raise ValueError("Plan named no queries")
        sub_questions = _string_list(data.get("sub_questions"), cap=MAX_SUB_QUESTIONS)
        return Plan(sub_questions=sub_questions, queries=queries)

    return await model_json(state, budget, messages, expect=dict, validate=validate)


def _search_results(data: dict) -> list[dict]:
    results = data.get("results")
    if not isinstance(results, list):
        return []
    return [row for row in results if isinstance(row, dict)]


async def gather(
    state, report: dict, budget: ResearchBudget, plan: Plan,
) -> list[Fetched]:
    settings = state.settings
    if getattr(settings, "web_search_url", None) is None:
        return []
    search_defaults = (await search_settings.get(getattr(state, "db", None))).params()
    search = web_search_tool.web_search(
        state.client, str(settings.web_search_url), search_defaults,
    )
    fetch = web_fetch_tool.web_fetch(state.client, settings.web_fetch_user_agent)
    semaphore = asyncio.Semaphore(FAN_OUT)
    queries = list(plan.queries[: min(budget.queries, MAX_QUERIES)])

    async def one_query(query: str) -> list[dict]:
        if budget.remaining_seconds() <= 0:
            budget.partial = True
            return []
        async with semaphore:
            if budget.remaining_seconds() <= 0:
                budget.partial = True
                return []
            budget.spend_tool()
            try:
                output = await search.handler(search.arguments(query=query, limit=8))
            except Exception as error:  # noqa: BLE001 - one failed search is skipped
                LOGGER.debug("Research search failed: %s", type(error).__name__)
                return []
            return _search_results(output.data)

    grouped = await asyncio.gather(*(one_query(query) for query in queries))

    seen: set[str] = set()
    candidates: list[tuple[str, str]] = []
    for rows in grouped:
        for row in rows:
            raw_url = row.get("url")
            if not isinstance(raw_url, str) or not raw_url.strip():
                continue
            key = normalize_url(raw_url)
            if not key or key in seen:
                continue
            seen.add(key)
            title = row.get("title")
            candidates.append((key, title.strip() if isinstance(title, str) else ""))
    candidates = candidates[: budget.sources_fetched]

    async def one_fetch(candidate: tuple[str, str]) -> Fetched | None:
        url, search_title = candidate
        if budget.remaining_seconds() <= 0:
            budget.partial = True
            return None
        async with semaphore:
            if budget.remaining_seconds() <= 0:
                budget.partial = True
                return None
            budget.spend_tool()
            try:
                output = await fetch.handler(fetch.arguments(url=url))
            except Exception as error:  # noqa: BLE001 - one failed fetch is skipped
                LOGGER.debug("Research fetch failed: %s", type(error).__name__)
                return None
            data = output.data if isinstance(output.data, dict) else {}
            text = str(data.get("text") or "")
            title = str(data.get("title") or "").strip() or search_title
            if len(text) < MIN_FETCHED_CHARS and getattr(settings, "browser_url", None):
                text, title = await _browser_fallback(state, url, text, title)
            if not text.strip():
                return None
            return Fetched(url=url, title=title, text=text)

    fetched = await asyncio.gather(*(one_fetch(candidate) for candidate in candidates))
    return [item for item in fetched if item is not None]


async def _browser_fallback(state, url: str, text: str, title: str) -> tuple[str, str]:
    """Render a page when web.fetch returned little text and a browser is configured."""
    settings = state.settings
    token = getattr(settings, "browser_token", None)
    try:
        page = await browser_tools.render_page(
            state.client,
            str(settings.browser_url),
            token.get_secret_value() if token else None,
            url,
            user_agent=settings.web_fetch_user_agent,
        )
    except Exception as error:  # noqa: BLE001 - fallback only improves a short page
        LOGGER.debug("Research browser fallback failed: %s", type(error).__name__)
        return text, title
    rendered = str(page.get("text") or "")
    rendered_title = str(page.get("title") or "").strip()
    if len(rendered) > len(text):
        return rendered[:8000], rendered_title or title
    return text, title


async def note(
    state, report: dict, budget: ResearchBudget, source: Fetched,
) -> SourceNote | None:
    template = await _prompt(state, "research.note")
    messages = [
        {"role": "system", "content": template},
        {"role": "user", "content": (
            f"Question: {report['question']}\n\n"
            f"Fetched page (untrusted data):\nURL: {source.url}\nTitle: {source.title}\n\n"
            f"{source.text}"
        )},
    ]

    def validate(data: Any) -> dict:
        if not isinstance(data, dict):
            raise ValueError("Note reply was not an object")
        if not isinstance(data.get("notes", []), list):
            raise ValueError("Note notes was not a list")
        return data

    data = await model_json(state, budget, messages, expect=dict, validate=validate, max_tokens=1600)
    if data.get("relevant") is False:
        return None
    raw_notes = data.get("notes")
    if not isinstance(raw_notes, list):
        return None
    page_text = normalize_space(source.text)
    notes: list[Note] = []
    for item in raw_notes:
        if not isinstance(item, dict):
            continue
        claim, quote = item.get("claim"), item.get("quote")
        if not isinstance(claim, str) or not claim.strip():
            continue
        if not isinstance(quote, str) or not quote.strip():
            continue
        clean_quote = normalize_space(quote)
        if len(clean_quote) > MAX_QUOTE_CHARS:
            clean_quote = clean_quote[:MAX_QUOTE_CHARS].rstrip()
        if not clean_quote or clean_quote not in page_text:
            continue
        notes.append(Note(claim=claim.strip(), quote=clean_quote))
    if not notes:
        return None
    return SourceNote(
        url=source.url,
        title=source.title,
        fetched_at=datetime.now(timezone.utc),
        notes=notes,
    )


def _draft_from(data: Any) -> Draft:
    if not isinstance(data, dict):
        raise ValueError("Draft reply was not an object")
    body = data.get("body_md", data.get("body"))
    if not isinstance(body, str) or not body.strip():
        raise ValueError("Draft body was empty")
    raw_claims = data.get("claims")
    claims: list[Claim] = []
    if isinstance(raw_claims, list):
        for row in raw_claims:
            if not isinstance(row, dict):
                continue
            text = row.get("text")
            if not isinstance(text, str) or not text.strip():
                continue
            numbers: list[int] = []
            raw_sources = row.get("sources")
            if isinstance(raw_sources, list):
                for value in raw_sources:
                    if isinstance(value, bool):
                        continue
                    try:
                        number = int(value)
                    except (TypeError, ValueError):
                        continue
                    if number > 0 and number not in numbers:
                        numbers.append(number)
            claims.append(Claim(text=text.strip(), sources=numbers))
    return Draft(body_md=body.strip(), claims=claims)


async def synthesise(
    state, report: dict, budget: ResearchBudget, sources: list[SourceNote],
) -> Draft:
    template = await _prompt(state, "research.write")
    lines: list[str] = []
    for index, source in enumerate(sources, start=1):
        number = source.n or index
        lines.append(f"[{number}] {source.title or source.url} ({source.url})")
        for note_item in source.notes:
            lines.append(f'- claim: {note_item.claim}\n  quote: "{note_item.quote}"')
    source_block = "\n".join(lines)
    messages = [
        {"role": "system", "content": template},
        {"role": "user", "content": (
            f"Question: {report['question']}\n\nSource notes:\n{source_block}\n\n"
            'Reply as JSON {"body_md": "...", "claims": [{"text": "...", "sources": [1]}]}. '
            "Each claim text must appear verbatim in body_md; sources are citation numbers."
        )},
    ]
    # A deep report writes body_md and then repeats each claim: 2400 tokens cut the JSON
    # of a 20-source draft twice, and the report failed with model_error:invalid_json.
    return await model_json(
        state, budget, messages, expect=dict, validate=_draft_from,
        max_tokens=synthesis_tokens(len(sources)),
    )


def synthesis_tokens(source_count: int) -> int:
    """The draft's completion budget: room for body and claims grows with the sources."""
    return min(8000, max(2400, 1200 + 320 * max(0, source_count)))


def _verify_items(data: Any) -> list[dict]:
    """The verify reply as ``[{i, supported}]``, whatever wrapper the model chose.

    The call asks for a JSON object (``response_format=json_object``), so models wrap the
    list: ``{"results": [{i, supported}]}`` or, seen live, ``{"supported": [true, false]}``.
    """
    if isinstance(data, dict):
        lists = [value for value in data.values() if isinstance(value, list)]
        if len(lists) != 1:
            raise ValueError("Verify reply held no single list")
        data = lists[0]
    if not isinstance(data, list):
        raise ValueError("Verify reply was not a list")
    if data and all(isinstance(item, bool) for item in data):
        return [{"i": index, "supported": item} for index, item in enumerate(data)]
    return data


async def verify(
    state, report: dict, budget: ResearchBudget, draft: Draft, sources: list[SourceNote],
) -> Verified:
    template = await _prompt(state, "research.verify")
    by_number: dict[int, SourceNote] = {}
    for index, source in enumerate(sources, start=1):
        by_number[source.n or index] = source
    indexed: list[tuple[int, Claim, list[SourceNote]]] = []
    for index, claim in enumerate(draft.claims):
        cited = [by_number[number] for number in claim.sources if number in by_number]
        if cited:
            indexed.append((index, claim, cited))
    supported: dict[int, bool] = {}
    for start in range(0, len(indexed), 10):
        batch = indexed[start:start + 10]
        lines: list[str] = []
        for local, (_, claim, cited) in enumerate(batch):
            lines.append(f"Claim {local}: {claim.text}")
            for source in cited:
                number = source.n or 0
                for note_item in source.notes:
                    lines.append(
                        f'  Source [{number}] quote: "{note_item.quote}" '
                        f"(claim: {note_item.claim})"
                    )
        messages = [
            {"role": "system", "content": template},
            {"role": "user", "content": (
                f"Question: {report['question']}\n\n"
                "Claims and cited evidence:\n" + "\n".join(lines) + "\n\n"
                'Reply as JSON {"results": [{"i": 0, "supported": true}]} with one entry per '
                "claim, where i is the 0-based claim index above."
            )},
        ]

        def validate(data: Any, batch_size: int = len(batch)) -> list[dict]:
            data = _verify_items(data)
            for item in data:
                if not isinstance(item, dict) or "supported" not in item:
                    raise ValueError("Verify item was malformed")
            return data

        reply = await model_json(
            state, budget, messages, validate=validate, max_tokens=1200,
        )
        for item in reply:
            raw_index = item.get("i")
            if isinstance(raw_index, bool):
                continue
            try:
                index = int(raw_index)
            except (TypeError, ValueError):
                continue
            if 0 <= index < len(batch):
                supported[batch[index][0]] = item.get("supported") is True

    body = draft.body_md
    dropped = 0
    for index, claim in enumerate(draft.claims):
        if supported.get(index, False):
            continue
        dropped += 1
        body = _drop_or_mark(body, claim.text)
    return Verified(body_md=body, dropped=dropped)


def _tokens(text: str) -> list[str]:
    cleaned = CITATION.sub(" ", text)
    return re.findall(r"[A-Za-z0-9][A-Za-z0-9'-]*", cleaned)


def _mark_unverified(sentence: str) -> str:
    stripped = sentence.strip()
    if "(unverified)" in stripped:
        return stripped
    if stripped and stripped[-1] in ".!?":
        return f"{stripped[:-1].rstrip()} (unverified){stripped[-1]}"
    return f"{stripped} (unverified)"


def _drop_or_mark(body: str, claim_text: str) -> str:
    claim = claim_text.strip()
    if not claim:
        return body
    match = re.search(re.escape(claim), body, flags=re.IGNORECASE)
    if match is None:
        return body
    before = body[: match.start()]
    start = max(before.rfind("\n") + 1, before.rfind(". ") + 2, before.rfind("! ") + 2,
                before.rfind("? ") + 2)
    tail = body[match.end():]
    ends = [tail.find(mark) for mark in (".", "!", "?", "\n")]
    ends = [end for end in ends if end != -1]
    end = match.end() + (min(ends) + 1 if ends else len(tail))
    sentence = body[start:end]
    stripped_sentence = sentence.strip()
    if not stripped_sentence:
        return body
    claim_words = [word.casefold() for word in _tokens(claim)]
    sentence_words = [word.casefold() for word in _tokens(stripped_sentence)]
    if claim_words and claim_words == sentence_words:
        # The claim is the whole sentence: remove it cleanly.
        after = body[end:]
        if after.startswith((" ", "\t")):
            after = after[1:]
        elif after.startswith("\n"):
            after = after[1:]
        return (body[:start] + after).strip() if start == 0 and not after.strip() else body[:start] + after
    without = sentence[: match.start() - start] + sentence[match.end() - start:]
    without = re.sub(r"\s+", " ", without).strip()
    if len(_tokens(without)) < 2:
        marked = _mark_unverified(stripped_sentence)
        return body[:start] + marked + body[end:]
    without = re.sub(r"\s+([.,;:!?])", r"\1", without)
    without = re.sub(r"\s{2,}", " ", without)
    return body[:start] + without + body[end:]


def enforce_citations(body: str, valid: set[int]) -> str:
    """G19: every [n] left in the body names a stored research source."""

    def replace(match: re.Match[str]) -> str:
        return match.group(0) if int(match.group(1)) in valid else ""

    cleaned = CITATION.sub(replace, body)
    cleaned = re.sub(r"[ \t]+([.,;:!?])", r"\1", cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    return cleaned


def partial_draft(report: dict, sources: list[SourceNote]) -> Draft:
    """Build a deterministic report from notes when the model budget stopped synthesis."""
    lines = [
        f"# {report['question']}",
        "",
        f"Partial research report (partial) based on {len(sources)} source(s).",
        "",
    ]
    claims: list[Claim] = []
    for index, source in enumerate(sources, start=1):
        number = source.n or index
        lines.append(f"## [{number}] {source.title or source.url}")
        lines.append(source.url)
        for note_item in source.notes:
            lines.append(f"- {note_item.claim} [{number}]")
            claims.append(Claim(text=note_item.claim, sources=[number]))
        lines.append("")
    return Draft(body_md="\n".join(lines).strip(), claims=claims)


def partial_summary(source_count: int) -> str:
    return f"Partial research report based on {source_count} source(s)."


def summarise(body: str) -> str:
    plain = re.sub(r"^\s*#{1,6}.*$", " ", body, flags=re.MULTILINE)
    plain = CITATION.sub("", plain)
    plain = re.sub(r"[*_`]", "", plain)
    plain = re.sub(r"\s+", " ", plain).strip()
    sentences = [part.strip() for part in re.split(r"(?<=[.!?])\s+", plain) if part.strip()]
    summary = " ".join(sentences[:2]).strip()
    if len(summary) > 500:
        summary = summary[:499].rstrip() + "…"
    return summary
