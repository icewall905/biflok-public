"""One message classified by the endpoint chain (MT-11, 03 §3.5, 04 §4.4–4.6, §4.9).

:func:`classify` builds the messages of one classification call, asks the profile's role and
then the fallback role, parses and validates each answer, and keeps the first valid one. A
role becomes an endpoint through :func:`model_settings.endpoint_for_role` and the saved role
map, the same seam ``hive.runner`` and the Desktop observer read: ``primary`` answers on the
``primary`` endpoint, ``fallback`` on the ``fallback`` endpoint, and a role the map points at
either settles there. The chain is ``[profile.model_role, "fallback"]`` resolved that way and
deduped by endpoint, so ``fallback`` asks only the fallback endpoint and ``primary`` asks the
primary and then the fallback. The raw answer is kept (clipped to 4 000 characters) only when
it was invalid, so a bad model answer can be debugged without storing good mail text. Every
role invalid or unavailable is an attempt failure: the result then carries an ``error`` and no
``classification`` and the caller retries (03 §3.7).

The message is untrusted (06 §6.1): it reaches the model only inside the delimited email block
of the user message that :func:`~biflok.mailtriage.prompt.build_messages` builds. There are no
tools, nothing the model says is executed, and no mail text is logged: an invalid answer logs
the role and its error code only.

Two code-side overrides run after validation (04 §4.6): the uncertain-dismissal safeguard and
the trusted-sender forcing. An empty message (no subject, no body) skips the model entirely
(04 §4.5.1).

Pictures are attached only to a vision-capable role, and no role or backend here carries a
vision flag (the Desktop observer decides by the endpoint's refusal, after the fact). So
pictures the caller supplies are never sent (04 §4.9): the user message carries no
``image_url`` part, its ``image_count`` is ``0`` (what is attached), and the image summary says
them not sent and how many were left out. ``llm.complete`` has no ``temperature`` parameter, so
``temperature = 0.1`` (04 §4.9) is not sent.

Token counts are not available per call: ``llm.complete`` returns only the reply text and keeps
its own token accounting, so ``ClassifyResult.tokens_in`` and ``tokens_out`` stay ``None``.
Metering is not lost — ``llm`` records every call through ``biflok.usage``, attributed to the
``postmaster`` bee by the scope this module holds around the calls.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from time import perf_counter
from typing import Any

from .. import llm, model_settings, usage
from ..hive import prompts
from . import prompt as prompt_builder
from . import validate
from .models import EXCERPT_CHARS, Classification, ExtractedMail, Profile

LOGGER = logging.getLogger(__name__)

# 04 §4.1: the prompt-registry keys of the system and user messages.
SYSTEM_KEY = "mailtriage.system"
USER_KEY = "mailtriage.user"
# 04 §4.9: the call's shape.
MAX_OUTPUT_TOKENS = 2_000
TIMEOUT_SECONDS = 90.0
# 02 §2.2: ``model_raw`` is clipped to 4 000 characters and kept only when invalid.
RAW_CHARS = EXCERPT_CHARS
# 04 §4.9: what a role without vision reads in the image summary.
IMAGES_NOT_SENT = "Images not sent: model has no vision"
# The bee whose budget and usage the calls count against (05 §5.1, README).
BEE_SLUG = "postmaster"
USAGE_KIND = "hive"
USAGE_DETAIL = "mailtriage:classify"

# 04 §4.4: the schema sent as ``response_format``. ``suspicious`` is optional.
RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "important": {"type": "boolean"},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "category": {
            "type": "string",
            "enum": [
                "security", "financial", "work", "personal", "health",
                "appointment", "delivery", "infrastructure", "marketing", "newsletter",
                "social", "spam", "other",
            ],
        },
        "reason": {"type": "string", "maxLength": 600},
        "notification": {"type": "string", "maxLength": 1_500},
        "suspicious": {"type": "boolean"},
    },
    "required": ["important", "confidence", "category", "reason", "notification"],
    "additionalProperties": False,
}
RESPONSE_FORMAT: dict[str, Any] = {
    "type": "json_schema",
    "json_schema": {"name": "mailtriage_classification", "schema": RESPONSE_SCHEMA, "strict": True},
}


@dataclass(frozen=True)
class ClassifyResult:
    """One classification attempt's outcome: the decision, or why there is none.

    ``classification`` is ``None`` only when every endpoint failed; then ``error`` says why
    (the last attempt's reason) and ``raw_if_invalid`` holds the last invalid answer, clipped to
    4 000 characters. ``model_role`` and ``model_name`` name the role that answered — or, when
    none did, the last one tried — and ``latency_ms`` is that role's own call time.

    ``tokens_in``/``tokens_out`` are always ``None``: ``llm.complete`` does not expose a call's
    usage. The call is still metered through ``biflok.usage`` under the ``postmaster`` bee.
    """

    classification: Classification | None = None
    model_role: str | None = None
    model_name: str | None = None
    latency_ms: int | None = None
    tokens_in: int | None = None
    tokens_out: int | None = None
    raw_if_invalid: str | None = None
    error: str | None = None


@dataclass(frozen=True)
class _Attempt:
    """One endpoint tried: the endpoint slot it settled on, its model, its call time, its failure."""

    role: str
    model_name: str
    latency_ms: int | None = None
    error: str | None = None


def _saved(state: Any) -> model_settings.ModelSettings | None:
    """The state's saved role map, the same seam ``hive.runner`` and the observer read."""
    saved = getattr(state, "model_overrides", None)
    if saved is not None:
        return saved
    endpoints = getattr(state, "model_role_endpoints", None)
    if isinstance(endpoints, Mapping) and endpoints:
        try:
            return model_settings.ModelSettings(role_endpoints=dict(endpoints))
        except ValueError:
            return None
    return None


def _attempt_order(
    profile: Profile, settings: Any, saved: model_settings.ModelSettings | None,
) -> list[tuple[Any, str]]:
    """The backends to try, in order, each with the endpoint it settled on (04 §4.9).

    The chain is the profile's role and then ``fallback``, each resolved through
    :func:`model_settings.endpoint_for_role` with the saved role map — including a role that
    maps to an endpoint this deployment has no backend for, which the resolver documents as
    settling on the primary. An endpoint reached twice (two roles on one endpoint) is asked
    once.
    """
    order: list[tuple[Any, str]] = []
    seen: set[tuple[int, str, str]] = set()
    for role in (profile.model_role, model_settings.FALLBACK_ROLE):
        chosen = model_settings.endpoint_for_role(role, settings, saved)
        if chosen is None:
            continue
        backend, endpoint = chosen
        key = (id(backend), endpoint)
        if key in seen:
            continue
        seen.add(key)
        order.append((backend, endpoint))
    return order


def _messages(
    system_text: str, user_template: str, profile: Profile, mail: ExtractedMail,
    corrections: Sequence[Mapping[str, Any]], images: Sequence[str],
) -> list[dict[str, Any]]:
    """The messages of one call, text only: no role here is known to see pictures (04 §4.9).

    The user text is built with no picture, so ``{image_count}`` is ``0`` — the count of what is
    attached — and its image summary is replaced by :func:`images_not_sent` when the caller
    supplied any.
    """
    built = prompt_builder.build_messages(system_text, user_template, profile, mail, corrections, [])
    system, user = built[0], built[-1]
    text = str(user["content"])
    if images:
        text = text.replace(prompt_builder.image_summary([]), images_not_sent(len(images)))
    return [system, {"role": "user", "content": text}]


def images_not_sent(count: int) -> str:
    """The image summary of a role without vision: none attached, and how many were left out."""
    return f"{IMAGES_NOT_SENT} ({count} not attached)"


async def _texts(state: Any, engine: Any) -> tuple[str, str]:
    """The system and user prompt bodies, the owner's override when the registry holds one."""
    system_text = await prompts.get(SYSTEM_KEY, engine)
    user_template = await prompts.get(USER_KEY, engine)
    return system_text, user_template


async def _ask(
    state: Any, backend: Any, messages: list[dict[str, Any]],
) -> tuple[str | None, int | None, str | None]:
    """One endpoint's answer: its text and its own call time, or the reason it could not answer."""
    client = getattr(state, "client", None)
    if client is None:
        return None, None, "no_client"
    started = perf_counter()
    try:
        text = await llm.complete(
            client, backend, messages, TIMEOUT_SECONDS,
            max_tokens=MAX_OUTPUT_TOKENS, response_format=RESPONSE_FORMAT, thinking=False,
        )
    except llm.ModelError as error:
        return None, int((perf_counter() - started) * 1000), error.reason
    except TimeoutError:
        return None, int((perf_counter() - started) * 1000), "timeout"
    return text, int((perf_counter() - started) * 1000), None


async def classify(
    state: Any,
    profile: Profile,
    mail: ExtractedMail,
    images: Sequence[str] | None = None,
    corrections: Sequence[Mapping[str, Any]] | None = None,
) -> ClassifyResult:
    """Classify ``mail`` for ``profile`` (03 §3.5), or say why no endpoint could.

    The profile's role and the fallback role are tried in order; the first valid answer is
    safeguarded (04 §4.6) and, for an always-important trusted sender, forced important. The
    calls are metered under the ``postmaster`` bee. Nothing is written; the caller stores the
    result.
    """
    if validate.is_message_empty(mail):
        return ClassifyResult(
            classification=validate.empty_message(), model_role=None, model_name=None,
        )

    settings = getattr(state, "settings", None)
    if settings is None:
        return ClassifyResult(error="no_endpoint")
    order = _attempt_order(profile, settings, _saved(state))
    if not order:
        return ClassifyResult(error="no_endpoint")
    engine = getattr(state, "db", None)
    system_text, user_template = await _texts(state, engine)
    pictures = list(images or [])
    messages = _messages(
        system_text, user_template, profile, mail, list(corrections or []), pictures,
    )

    attempts: list[_Attempt] = []
    last_raw: str | None = None
    usage_token = usage.push(USAGE_KIND, BEE_SLUG, USAGE_DETAIL)
    try:
        for backend, endpoint in order:
            text, latency, failure = await _ask(state, backend, messages)
            if text is None:
                attempts.append(_Attempt(endpoint, backend.model, latency, failure or "no_answer"))
                continue
            classification, problem = validate.validate(validate.parse_answer(text), mail)
            if classification is None:
                attempts.append(_Attempt(endpoint, backend.model, latency, problem or "invalid_answer"))
                last_raw = text
                LOGGER.info(
                    "Mail triage model answer from %s was invalid (%s)",
                    endpoint, problem or "invalid_answer",
                )
                continue
            classification = validate.safeguard(
                classification, mail, profile.uncertain_threshold,
            )
            if profile.trusted_always_important and validate.is_trusted(mail, profile.trusted_senders):
                classification = validate.force_trusted(classification, mail, profile.trusted_senders)
            classification = classification.model_copy(update={"model_name": backend.model})
            return ClassifyResult(
                classification=classification,
                model_role=endpoint,
                model_name=backend.model,
                latency_ms=latency,
                raw_if_invalid=None,
                error=None,
            )
    finally:
        usage.pop(usage_token)

    last = attempts[-1] if attempts else None
    return ClassifyResult(
        model_role=last.role if last is not None else None,
        model_name=last.model_name if last is not None else None,
        latency_ms=last.latency_ms if last is not None else None,
        raw_if_invalid=last_raw[:RAW_CHARS] if last_raw is not None else None,
        error=last.error if last is not None else "no_endpoint",
    )


__all__ = [
    "BEE_SLUG",
    "IMAGES_NOT_SENT",
    "RAW_CHARS",
    "RESPONSE_FORMAT",
    "RESPONSE_SCHEMA",
    "ClassifyResult",
    "classify",
    "images_not_sent",
]
