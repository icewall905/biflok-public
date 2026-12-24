"""Photo analysis for Hale (HB-18, 04 §4.9).

A chat message carrying a picture runs three steps, in this order:

1. **Stash** it through HealthHub ``POST /photos`` (:meth:`HealthHubClient.stash_photo`,
   ``{data_b64, mime} -> {photo_path}``) so the next food log can claim it. The stash
   happens before the vision call, as in n8n's "Photo To Base64" node; a stash failure
   is logged and swallowed, because the reply is worth more than the thumbnail.
2. **One vision call** on model role ``vision`` (``model_settings.VISION_ROLE``) with
   the ``health.photo`` prompt (:data:`PROMPT_KEY`, ported from the n8n "Analyse Photo"
   prompt). It expects JSON ``{kind: meal|fridge|other, items[{name, g_est, confidence}],
   note}``; the n8n shape (``description``, ``portion``, ``label``) is also accepted.
   On a call failure (transport, endpoint refusing the image, ...) it retries once on
   role ``primary`` when the caller says that endpoint accepts images (n8n's "Analyse
   Photo Fallback"); a refusal or failure there, non-JSON output or invalid JSON yields
   the fixed "photo could not be read" block and never raises.
3. **Render** the parsed answer as a ``PHOTO ANALYSIS`` context block for the chat run
   (04 §4.9, shaped like n8n's "Format Photo Analysis"). ``chat_cleanoutput.js`` reads
   the first ``PHOTO ANALYSIS`` line and the ``What the camera shows:`` line, so both
   are always present, including on the unreadable block.

Prompt seam: ``health/prompt.py`` and the registry default for ``health.photo`` are
created by HB-11c (not this ticket). :data:`DEFAULT_PHOTO_PROMPT` is the module's port
of the n8n prompt and :data:`PROMPT_KEY` its registry key; HB-11c/HB-19 wire it by
passing ``prompt=await prompts.get(PROMPT_KEY, db)`` to :func:`analyze_photo` without
touching this logic. The model call and the HealthHub client are injected so tests use
fakes and ``httpx.MockTransport`` only (no real network, model endpoint or database).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
import json
import logging
import math
import re
from typing import Any

from .. import images, llm, model_settings
from .prompt import HEALTH_PHOTO

logger = logging.getLogger(__name__)

#: The prompt-registry key HB-11c ports the n8n "Analyse Photo" prompt into.
PROMPT_KEY = "health.photo"

#: The one prompt text shared with the registry default (:data:`HEALTH_PHOTO` in
#: ``biflok.health.prompt``) so the two cannot diverge.
DEFAULT_PHOTO_PROMPT = HEALTH_PHOTO

#: The block for a failed vision call or output that is not valid JSON (04 §4.9).
UNREADABLE_BLOCK = (
    "PHOTO ANALYSIS: the photo could not be read. Say so briefly and ask the user to "
    "describe it in a few words, or send it again. Do not invent food."
)

CAPTION_OUTRANKS = (
    "THE CAPTION OUTRANKS THIS ANALYSIS. Where the two disagree, believe the caption. If "
    "it names the food or gives weights, log what it says. If it points at another meal - "
    "\"same as yesterday\", \"the usual\", \"rest of last night's\" - then that meal IS the "
    "answer: call health.day_log for the day it refers to, reuse those components and log those."
)
MEAL_INSTRUCTION = (
    "This is a MEAL photo: resolve the components with the nutrition resolver and log it now "
    "with source=\"photo\" and a note recording the confidence, without asking permission "
    "first. Then say what you logged, showing the assumption you made, and invite a "
    "correction."
)
MEAL_TODAY = (
    "This photo was sent just now: log it for TODAY (leave the date empty) unless the "
    "caption itself names another day. Dates discussed in earlier turns do NOT carry over "
    "to a new photo."
)
FRIDGE_INSTRUCTION = (
    "This is a FRIDGE/PANTRY photo: do NOT log it as a meal. Record the visible items as "
    "pantry notes, then suggest 2-3 realistic meals that use what is actually there and fit "
    "their targets, and offer to save them with the meal plan."
)
OTHER_INSTRUCTION = "This photo is not food. Respond to whatever the user asked."
VIEW_ROLES = (model_settings.VISION_ROLE, model_settings.PRIMARY_ROLE)
KINDS = ("meal", "fridge", "other")

PHOTO_TIMEOUT_SECONDS = 60.0
PHOTO_MAX_TOKENS = 2048

# Bounds on untrusted model output before it enters the prompt context (07 §7.3).
MAX_DESCRIPTION = 2000
MAX_NOTE = 600
MAX_ITEM_NAME = 120
MAX_ITEM_TEXT = 200
MAX_CONFIDENCE = 40
MAX_CAPTION = 500
MAX_ITEMS = 30

_THINK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_FENCE = re.compile(r"```(?:json)?", re.IGNORECASE)
_GRAMS = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:g|ml)\b", re.IGNORECASE)

ModelCall = Callable[[str, list[dict[str, Any]]], Awaitable[str]]


@dataclass(frozen=True)
class PhotoItem:
    """One visible component from the vision answer."""

    name: str
    g_est: float | None = None
    confidence: str | None = None
    portion: str | None = None
    prep: str | None = None
    notes: str | None = None


@dataclass(frozen=True)
class PhotoAnalysis:
    """The validated vision answer: ``{kind, items, note}`` plus the n8n extras."""

    kind: str
    items: tuple[PhotoItem, ...] = ()
    note: str | None = None
    description: str | None = None
    confidence: str | None = None


@dataclass(frozen=True)
class PhotoResult:
    """What the chat run receives: the context block and what was stashed."""

    block: str
    analysis: PhotoAnalysis | None = None
    photo_path: str | None = None
    stashed: bool = False

    @property
    def kind(self) -> str | None:
        return self.analysis.kind if self.analysis is not None else None


def _line(value: Any) -> str:
    """One piece of model or user text on a single line."""
    return " ".join(str(value or "").split())


def _clip(value: Any, limit: int) -> str:
    return _line(value)[:limit].strip()


def _grams(value: Any, portion: Any) -> float | None:
    """A gram estimate from the explicit field, else from a portion like "~180 g"."""
    number = math.nan
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            number = float(value)
        except OverflowError:
            number = math.nan
    elif isinstance(value, str) and value.strip():
        try:
            number = float(value.strip().replace(",", "."))
        except (ValueError, OverflowError):
            number = math.nan
    if math.isfinite(number):
        return round(number, 1)
    matches = _GRAMS.findall(_line(portion))
    if not matches:
        return None
    try:
        portion_number = float(matches[-1].replace(",", "."))
    except (ValueError, OverflowError):
        return None
    return round(portion_number, 1) if math.isfinite(portion_number) else None


def _clean_model_text(raw: str) -> str:
    """The answer with thinking and code fences stripped, as n8n does."""
    text = _THINK.sub("", str(raw or ""))
    return _FENCE.sub("", text).strip()


# Top-level keys of a photo answer (04 §4.9 ``kind``/``items``/``note`` and n8n's
# ``description``/``items``), not a nested item or an arbitrary mapping.
ANALYSIS_KEYS = ("kind", "items", "description")


def _is_analysis_shape(value: Any) -> bool:
    return isinstance(value, Mapping) and any(key in value for key in ANALYSIS_KEYS)


def _json_object(text: str) -> Mapping[str, Any] | None:
    """A photo-answer JSON object, scanning outer ``{...}`` blocks when prose surrounds it.

    The whole text must pass shape validation when it parses as JSON; otherwise only
    outermost balanced objects are considered (last first), so a nested item's ``note``
    never masquerades as the root answer.
    """
    try:
        value: object = json.loads(text)
    except (ValueError, RecursionError):
        pass
    else:
        if isinstance(value, Mapping) and _is_analysis_shape(value):
            return value
        return None
    decoder = json.JSONDecoder()
    found: list[tuple[int, int, object]] = []
    for start, char in enumerate(text):
        if char != "{":
            continue
        try:
            candidate, end = decoder.raw_decode(text, start)
        except (ValueError, RecursionError):
            continue
        found.append((start, end, candidate))
    roots = [
        entry for entry in found
        if not any(other_start < entry[0] and entry[1] <= other_end
                   for other_start, other_end, _ in found)
    ]
    for _start, _end, candidate in reversed(roots):
        if isinstance(candidate, Mapping) and _is_analysis_shape(candidate):
            return candidate
    return None


def parse_analysis(raw: str | None) -> PhotoAnalysis | None:
    """Validate the vision answer, or None when it is not valid JSON of the right shape."""
    text = _clean_model_text(raw or "")
    if not text:
        return None
    value = _json_object(text)
    if not isinstance(value, Mapping):
        return None
    raw_kind = _line(value.get("kind")).casefold()
    # n8n's "label" kind has no separate branch in 04 §4.9; it is answered as "other".
    kind = raw_kind if raw_kind in KINDS else "other"
    confidence = _clip(value.get("confidence"), MAX_CONFIDENCE) or None
    raw_items = value.get("items")
    items: list[PhotoItem] = []
    if isinstance(raw_items, list):
        for raw_item in raw_items[:MAX_ITEMS]:
            if not isinstance(raw_item, Mapping):
                continue
            name = _clip(raw_item.get("name"), MAX_ITEM_NAME)
            if not name:
                continue
            items.append(PhotoItem(
                name=name,
                g_est=_grams(raw_item.get("g_est"), raw_item.get("portion")),
                confidence=_clip(raw_item.get("confidence"), MAX_CONFIDENCE) or confidence,
                portion=_clip(raw_item.get("portion"), MAX_ITEM_TEXT) or None,
                prep=_clip(raw_item.get("prep"), MAX_ITEM_TEXT) or None,
                notes=_clip(raw_item.get("notes"), MAX_ITEM_TEXT) or None,
            ))
    return PhotoAnalysis(
        kind=kind,
        items=tuple(items),
        note=_clip(value.get("note"), MAX_NOTE) or None,
        description=_clip(value.get("description"), MAX_DESCRIPTION) or None,
        confidence=confidence,
    )


def _item_line(item: PhotoItem) -> str:
    details: list[str] = []
    if item.g_est is not None:
        details.append(f"~{item.g_est:g} g")
    elif item.portion:
        details.append(item.portion)
    if item.confidence:
        details.append(f"confidence {item.confidence}")
    text = f"- {item.name}" + (f" ({', '.join(details)})" if details else "")
    if item.prep:
        text += f" [{item.prep}]"
    if item.notes:
        text += f" - {item.notes}"
    return text


def render_block(analysis: PhotoAnalysis, caption: str | None = None) -> str:
    """The ``PHOTO ANALYSIS`` context block for one parsed answer (04 §4.9)."""
    lines = [
        f"PHOTO ANALYSIS (kind={analysis.kind}, confidence={analysis.confidence or 'unknown'})",
    ]
    names = ", ".join(item.name for item in analysis.items)
    shows = (analysis.description or analysis.note
             or (f"{analysis.kind} photo: {names}" if names else "")
             or "nothing described")
    lines.append(f"What the camera shows: {shows}")
    caption_text = _clip(caption, MAX_CAPTION)
    if caption_text:
        lines.append(f"User's caption: {caption_text}")
        lines.append(CAPTION_OUTRANKS)
    if analysis.kind == "meal":
        if analysis.items:
            lines.extend(_item_line(item) for item in analysis.items)
        else:
            lines.append("- (no items listed)")
        lines.append(MEAL_INSTRUCTION)
        lines.append(MEAL_TODAY)
    elif analysis.kind == "fridge":
        visible = ", ".join(
            item.name + (f" ({item.g_est:g} g)" if item.g_est is not None
                         else f" ({item.portion})" if item.portion else "")
            for item in analysis.items
        )
        lines.append(f"Visible items: {visible or 'none identified'}")
        lines.append(FRIDGE_INSTRUCTION)
    else:
        lines.append(OTHER_INSTRUCTION)
    if analysis.note and analysis.note != shows:
        lines.append(f"Vision note: {analysis.note}")
    return "\n".join(lines)


def build_messages(
    prompt: str, image_url: str, caption: str | None = None,
) -> list[dict[str, Any]]:
    """The one vision request: ported prompt, optional caption, checked picture.

    The picture rides under :data:`biflok.images.KEY`, so ``llm.completion_request`` turns
    it into the text and ``image_url`` content parts n8n sent (via :func:`images.wire`).
    """
    text = str(prompt)
    caption_text = _clip(caption, MAX_CAPTION)
    if caption_text:
        text += "\n\nThe user said: " + caption_text
    return [{"role": "user", "content": text, images.KEY: [image_url]}]


def model_call(
    client: Any, settings: Any, saved: Any | None = None, *,
    timeout: float = PHOTO_TIMEOUT_SECONDS, max_tokens: int = PHOTO_MAX_TOKENS,
) -> ModelCall:
    """A :data:`ModelCall` over ``llm.complete``, resolving each role through ``model_settings``."""
    async def call(role: str, messages: list[dict[str, Any]]) -> str:
        chosen = model_settings.endpoint_for_role(role, settings, saved)
        if chosen is None:
            raise llm.ModelError("no_endpoint")
        backend, _endpoint = chosen
        # Thinking is off so a reasoning model does not spend the whole budget before JSON.
        return await llm.complete(
            client, backend, messages, timeout, max_tokens=max_tokens, thinking=False,
        )

    return call


async def analyze_photo(
    image: str, *, client: Any, call_model: ModelCall, caption: str | None = None,
    prompt: str | None = None, person: str | None = None,
    accepts_images: Callable[[str], bool] | None = None,
) -> PhotoResult:
    """Stash one chat picture, analyse it on role ``vision`` and render its context block.

    ``image`` is a base64 ``data:`` URL checked by :func:`biflok.images.checked`; a bad
    picture raises ``ValueError`` before any stash or vision call. ``client`` is a
    HealthHub client (anything with ``async stash_photo(data_b64, mime, ...)``) and
    ``call_model(role, messages)`` returns the model's text, raising on failure. A stash
    failure is swallowed. A vision-call failure retries once on ``primary`` when
    ``accepts_images("primary")`` is true (default: yes, response-driven like n8n); the
    block says "photo could not be read" when no call or no valid JSON succeeds.
    """
    image_url = images.checked(image)
    match = images.DATA_URL.match(image_url)
    assert match is not None  # checked() returns a data URL in DATA_URL's shape
    data_b64, mime = match[2], match[1]

    photo_path: str | None = None
    stashed = False
    try:
        if person is None:
            answer = await client.stash_photo(data_b64=data_b64, mime=mime)
        else:
            answer = await client.stash_photo(data_b64=data_b64, mime=mime, person=person)
        stashed = True
        if isinstance(answer, Mapping) and isinstance(answer.get("photo_path"), str):
            photo_path = answer["photo_path"]
    except Exception:  # noqa: BLE001 - n8n swallows stash failures before the vision call
        logger.warning("Photo stash failed; continuing with the analysis")

    messages = build_messages(prompt if prompt is not None else DEFAULT_PHOTO_PROMPT,
                              image_url, caption)
    raw: str | None = None
    for role in VIEW_ROLES:
        if role == "primary" and accepts_images is not None and not accepts_images(role):
            break
        try:
            raw = await call_model(role, messages)
        except Exception as error:  # noqa: BLE001 - a failed vision call is a readable block
            logger.warning("Photo analysis failed on the %s role (%s)", role,
                           type(error).__name__)
            continue
        break

    analysis = parse_analysis(raw) if raw is not None else None
    if analysis is None:
        return PhotoResult(block=UNREADABLE_BLOCK, photo_path=photo_path, stashed=stashed)
    return PhotoResult(block=render_block(analysis, caption), analysis=analysis,
                       photo_path=photo_path, stashed=stashed)


__all__ = [
    "CAPTION_OUTRANKS", "DEFAULT_PHOTO_PROMPT", "FRIDGE_INSTRUCTION", "KINDS",
    "MAX_ITEMS", "MEAL_INSTRUCTION", "MEAL_TODAY", "OTHER_INSTRUCTION", "PROMPT_KEY",
    "PhotoAnalysis", "PhotoItem", "PhotoResult", "UNREADABLE_BLOCK", "analyze_photo",
    "build_messages", "model_call", "parse_analysis", "render_block",
]
