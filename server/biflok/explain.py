"""Plain-language explanations of a recorded turn for the console."""

import json

import httpx

from . import llm
from .config import Settings

MAX_LOG = 24000
MAX_TEXT = 2000
MAX_JSON = 3000
TIMEOUT = 20.0
MAX_TOKENS = 700

SYSTEM = """You explain recorded turns of a household voice assistant to its owner, who is not an engineer.

You receive the complete stored log of one turn: metadata, stage timings, and, when retained, the input, reply, progress updates, request context, configured models and diagnostics.

Write a short, plain-language explanation:
1. What the assistant understood and what it did or replied.
2. Anything that may not have worked: errors, timeouts, fallbacks, retries, empty or silent replies, missing data, unusual timings, or a reply that does not fit the request. For each problem, say plainly what the owner could check or change.
3. If messages were not retained, say which parts you cannot judge.

Use short paragraphs or bullets, and spell stage names out in ordinary words (for example "route.conversation" is the routing decision). Write plain text for a web page: no Markdown, no asterisks for emphasis, no headings, no code fences. Do not invent details, do not repeat secrets, and do not propose code changes. If everything looks healthy, say so in one sentence."""


def clip(value: str, limit: int) -> str:
    return value if len(value) <= limit else value[:limit] + " …[truncated]"


def number(value: object) -> str:
    try:
        return f"{float(value):.1f}"
    except (TypeError, ValueError):
        return str(value)


def build_log(trace: dict) -> str:
    """Render one stored trace as the bounded text the model reads."""
    lines = [
        "Recorded turn",
        f"Turn: #{trace['id']}",
        f"Turn UUID: {trace['turn_id']}",
        f"Recorded at: {trace['created_at']}",
        f"Source: {trace['source']}",
        f"Outcome: {trace['outcome']}",
        f"Total duration: {number(trace['duration_ms'])} ms",
        f"Assistant revision: {trace['revision']}",
    ]
    followup = trace.get("followup") or {}
    if followup.get("comment"):
        lines.append(f"Owner's follow-up note: {clip(str(followup['comment']), 1000)}")

    spans = trace.get("spans") or []
    lines.append("")
    lines.append(f"Stages ({len(spans)} recorded, in the order they ran):")
    for span in spans[:200]:
        lines.append(
            f"- {span.get('stage')}: started +{number(span.get('offset_ms'))} ms, "
            f"lasted {number(span.get('duration_ms'))} ms, outcome {span.get('outcome')}"
        )

    messages = trace.get("messages")
    lines.append("")
    if not messages:
        lines.append("Messages: not retained for this turn, so only timing, stages and outcome are available.")
        return clip("\n".join(lines), MAX_LOG)

    lines.append("Messages (retained):")
    lines.append(f"- Input: {clip(str(messages.get('input') or ''), MAX_TEXT) or '(empty)'}")
    lines.append(f"- Reply: {clip(str(messages.get('output') or ''), MAX_TEXT) or '(no reply)'}")
    if messages.get("silent"):
        lines.append("- The assistant stayed silent for this turn.")
    progress = messages.get("progress") or []
    if progress:
        lines.append(f"- Progress updates ({len(progress)}):")
        lines.extend(f"  - {clip(str(update), 300)}" for update in progress[:20])
    if context := messages.get("context"):
        lines.append("- Request context:")
        lines.append(clip(json.dumps(context, indent=2, ensure_ascii=False, default=str), MAX_JSON))
    if models := messages.get("models"):
        lines.append(f"- Configured models: {json.dumps(models, ensure_ascii=False, default=str)}")
    diagnostics = messages.get("diagnostics") or []
    if diagnostics:
        lines.append(f"- Diagnostics ({len(diagnostics)} entries):")
        for entry in diagnostics[:20]:
            lines.append(clip(json.dumps(entry, indent=2, ensure_ascii=False, default=str), 1500))
    return clip("\n".join(lines), MAX_LOG)


async def explain(client: httpx.AsyncClient, settings: Settings, trace: dict) -> tuple[str, str]:
    """Ask the configured model to explain the turn; return the text and the model used."""
    used = {"model": settings.primary.model}

    def record(stage: str, started: float, outcome: str) -> None:
        if stage == "model.fallback" and outcome == "ok" and settings.fallback is not None:
            used["model"] = settings.fallback.model

    text = await llm.answer(
        client,
        settings,
        [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": "Explain this turn to its owner.\n\n" + build_log(trace)},
        ],
        record,
        timeout=TIMEOUT,
        max_tokens=MAX_TOKENS,
    )
    return text, used["model"]
