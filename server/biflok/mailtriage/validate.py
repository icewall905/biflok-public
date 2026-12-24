"""Parse, validate and safeguard one model answer (MT-10, 04 §4.4–4.6, 03 §3.5).

The model's answer is untrusted data (06 §6.1): it is parsed as JSON, never executed, and every
field is checked before the pipeline reads it. It is pure, with no I/O and nothing logged:

- :func:`parse_answer` reads the answer text, tolerating a fenced ```json block and up to three
  ``{"output": {...}}`` wrappers (n8n parity, 04 §4.4). Anything else is ``None``.
- :func:`empty_message` is the answer for a message with neither subject nor body: 04 §4.5.1
  skips the model and classifies it ``important=true, category=other, reason="Empty message"``.
- :func:`validate` turns a parsed answer into a :class:`~biflok.mailtriage.models.Classification`
  or the safe ``error`` the attempt is retried with (04 §4.5).
- :func:`safeguard` upgrades an uncertain dismissal into an alert (04 §4.6), and
  :func:`force_trusted` forces an important verdict from a trusted sender (04 §4.6).

Alert templates are the owner's prompt-registry text. Mail values (sender, subject) are only
only ever appended as plain text (:func:`render_alert`), never inserted into a template by
``str.format``, so a subject that reads ``{from}`` stays those words. Nothing here logs.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from typing import Any, cast

from ..hive import prompts
from .models import CATEGORIES, Classification, ExtractedMail

# 04 §4.4: at most this many ``{"output": {...}}`` wrappers are unwrapped.
MAX_WRAPPERS = 3
# 04 §4.4: the field bounds.
REASON_CHARS = 600
NOTIFICATION_CHARS = 1_500
# 04 §4.5.1: the answer for a message with no subject and no body.
EMPTY_REASON = "Empty message"
# 04 §4.6: the alert of an uncertain dismissal, and the prefix of its reason.
UNCERTAIN_ALERT_KEY = "mailtriage.uncertain_alert"
UPGRADE_PREFIX = "Uncertain dismissal (confidence {confidence:.2f}): "

# 04 §4.5.3, verbatim from n8n: a reason must not claim the content was missing.
EMPTY_CONTENT_CLAIM = re.compile(
    r"(?:no|missing|empty|without|not provided|unable to (?:access|read|see))\s+"
    r"(?:email|message|content|body)|"
    r"(?:email|message|content|body)\s+(?:was|is)\s+(?:not provided|missing|empty|unavailable)",
    re.IGNORECASE,
)

# The two placeholders an alert template may carry (04 §4.6–4.7).
ALERT_FROM = "{from}"
ALERT_SUBJECT = "{subject}"

# 04 §4.4: the required fields. ``suspicious`` is optional (defaults false).
REQUIRED = ("important", "confidence", "category", "reason", "notification")

_FENCE = re.compile(
    r"\A\s*```[ \t]*[A-Za-z0-9_-]*[ \t]*\r?\n(?P<body>.*?)\r?\n?[ \t]*```\s*\Z",
    re.DOTALL,
)


# ---------------------------------------------------------------------------
# Parsing (04 §4.4)
# ---------------------------------------------------------------------------


def _unwrap(value: object) -> object:
    """Open up to ``MAX_WRAPPERS`` ``{"output": {...}}`` wrappers when that is all there is."""
    for _ in range(MAX_WRAPPERS):
        if not isinstance(value, dict) or set(value) != {"output"}:
            break
        value = value["output"]
    return value


def parse_answer(raw: Any) -> dict[str, Any] | None:
    """The JSON object in ``raw``, or ``None`` when it does not hold exactly one.

    Tolerates a fenced ```json block around the object and ``{"output": {...}}`` wrapping up to
    three levels deep. The text is only parsed as JSON; nothing in it is executed.
    """
    if isinstance(raw, dict):
        value = _unwrap(raw)
        return value if isinstance(value, dict) else None
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    fenced = _FENCE.match(text)
    if fenced is not None:
        text = fenced.group("body").strip()
    try:
        value = json.loads(text)
    except (ValueError, RecursionError):
        return None
    value = _unwrap(value)
    return value if isinstance(value, dict) else None


# ---------------------------------------------------------------------------
# Validation (04 §4.5)
# ---------------------------------------------------------------------------


def is_message_empty(mail: ExtractedMail) -> bool:
    """True when the message has neither subject nor body (04 §4.5.1)."""
    return not (mail.subject or "").strip() and not (mail.text or "").strip()


def empty_message() -> Classification:
    """The classification of a message with neither subject nor body (04 §4.5.1)."""
    return Classification(
        important=True,
        confidence=1.0,
        category="other",
        reason=EMPTY_REASON,
        notification="",
        decided_by="empty_message",
    )


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def validate(answer: Any, mail: ExtractedMail) -> tuple[Classification | None, str]:
    """Check one parsed model answer (04 §4.5); answer ``(classification, "")`` or ``(None, error)``.

    The error is a short, fixed code safe to store as the item's ``last_error`` (06 §6.4); it
    never repeats the answer or the mail. A message with neither subject nor body is answered
    by :func:`empty_message` instead, so a caller may check :func:`is_message_empty` first.
    """
    if is_message_empty(mail):
        return None, "empty_message"
    if not isinstance(answer, dict):
        return None, "not_an_object"
    missing = [field for field in REQUIRED if field not in answer]
    if missing:
        return None, f"missing:{','.join(missing)}"

    important = answer["important"]
    if not isinstance(important, bool):
        return None, "important_not_bool"

    confidence = answer["confidence"]
    if not _is_number(confidence):
        return None, "confidence_not_number"
    # The range check comes before ``float``: a huge JSON integer (10**400) is a number but
    # cannot become a float, and is an out-of-range confidence, not a crash (04 §4.5.2).
    number = cast(int | float, confidence)
    if not 0 <= number <= 1:
        return None, "confidence_out_of_range"
    confidence = float(number)

    category = answer["category"]
    if not isinstance(category, str) or not category.strip():
        return None, "category_empty"
    category = category.strip()
    coerced = category.casefold()
    if coerced not in CATEGORIES:
        coerced = "other"

    reason = answer["reason"]
    if not isinstance(reason, str) or not reason.strip():
        return None, "reason_empty"
    reason = reason.strip()[:REASON_CHARS]
    # The claim is a hallucination only when there was a body to read: a message whose body
    # really is empty (subject only, or attachments only) may truthfully be called empty.
    if (mail.text or "").strip() and EMPTY_CONTENT_CLAIM.search(reason):
        return None, "reason_claims_empty_content"

    notification = answer["notification"]
    if not isinstance(notification, str):
        return None, "notification_not_string"
    if important and not notification.strip():
        return None, "notification_empty_for_important"
    notification = notification.strip()[:NOTIFICATION_CHARS]

    suspicious = answer.get("suspicious", False)
    if not isinstance(suspicious, bool):
        return None, "suspicious_not_bool"

    return Classification(
        important=important,
        confidence=confidence,
        category=cast(Any, coerced),
        reason=reason,
        notification=notification,
        suspicious=suspicious,
    ), ""


# ---------------------------------------------------------------------------
# Alerts (04 §4.6) and the code-side overrides
# ---------------------------------------------------------------------------


def render_alert(template: str, mail: ExtractedMail) -> str:
    """The alert ``template`` with ``{from}`` and ``{subject}`` replaced by plain mail text.

    Concatenation, never ``str.format`` on mail content: only the two known placeholders
    expand and a subject that reads ``{from}`` stays those words. Other placeholders (the
    failure alert's ``{attempts}``) are left as they are for their own renderer.
    """
    name = mail.from_name or ""
    sender = name if name and name != mail.from_addr else mail.from_addr
    values = {ALERT_FROM: sender or "", ALERT_SUBJECT: mail.subject or ""}
    pieces: list[str] = []
    start = 0
    pattern = re.escape(ALERT_FROM) + "|" + re.escape(ALERT_SUBJECT)
    for match in re.finditer(pattern, template):
        pieces.append(template[start : match.start()])
        pieces.append(values[match.group(0)])
        start = match.end()
    pieces.append(template[start:])
    return "".join(pieces)


def uncertain_alert(mail: ExtractedMail, template: str | None = None) -> str:
    """The rendered ``mailtriage.uncertain_alert`` for ``mail`` (04 §4.6)."""
    if template is None:
        template = prompts.cached(UNCERTAIN_ALERT_KEY)
    return render_alert(template, mail)[:NOTIFICATION_CHARS]


def safeguard(
    c: Classification,
    mail: ExtractedMail,
    threshold: float,
    template: str | None = None,
) -> Classification:
    """Upgrade an uncertain dismissal into an important alert (04 §4.6).

    When ``important`` is false and ``confidence < threshold`` the result is important and
    ``upgraded``, its reason prefixed with ``Uncertain dismissal (confidence X.XX): `` and its
    notification the rendered ``uncertain_alert``. Otherwise ``c`` is returned unchanged.
    """
    if c.important or not c.confidence < threshold:
        return c
    prefix = UPGRADE_PREFIX.format(confidence=c.confidence)
    reason = (prefix + c.reason)[:REASON_CHARS]
    return c.model_copy(
        update={
            "important": True,
            "upgraded": True,
            "reason": reason,
            "notification": uncertain_alert(mail, template),
        }
    )


def trusted_entries(trusted_senders: object) -> list[str]:
    """The trusted-sender entries of a profile's text: one per line, comma or semicolon."""
    if isinstance(trusted_senders, str):
        parts = re.split(r"[\n,;]+", trusted_senders)
    elif isinstance(trusted_senders, Iterable):
        parts = [str(part) for part in trusted_senders if part is not None]
    else:
        return []
    return [part.strip() for part in parts if part and part.strip()]


def is_trusted(mail: ExtractedMail, trusted_senders: object) -> bool:
    """True when the sender's address or ``@domain`` is in ``trusted_senders``."""
    address = (mail.from_addr or "").strip().casefold()
    if not address or "@" not in address:
        return False
    domain = address.rsplit("@", 1)[1]
    for entry in trusted_entries(trusted_senders):
        needle = entry.casefold()
        if needle.startswith("@") and domain == needle[1:]:
            return True
        if needle == address:
            return True
    return False


def force_trusted(
    c: Classification,
    mail: ExtractedMail,
    trusted_senders: object,
) -> Classification:
    """Force ``important`` for a trusted sender of an always-important profile (04 §4.6).

    The model still ran (its summary is kept); the verdict is code's. An important result is
    its own alert, so an empty notification gets a short one. ``forced_by`` is
    ``trusted_sender``, which :class:`~biflok.mailtriage.models.Classification` records as its
    ``decided_by``, the nearest field the model allows.
    """
    if not is_trusted(mail, trusted_senders):
        return c
    update: dict[str, Any] = {"important": True, "decided_by": "trusted_sender"}
    if not c.notification.strip():
        update["notification"] = uncertain_alert(mail)[:NOTIFICATION_CHARS]
    return c.model_copy(update=update)


__all__ = [
    "ALERT_FROM",
    "ALERT_SUBJECT",
    "EMPTY_CONTENT_CLAIM",
    "EMPTY_REASON",
    "MAX_WRAPPERS",
    "NOTIFICATION_CHARS",
    "REASON_CHARS",
    "UNCERTAIN_ALERT_KEY",
    "UPGRADE_PREFIX",
    "empty_message",
    "force_trusted",
    "is_message_empty",
    "is_trusted",
    "parse_answer",
    "render_alert",
    "safeguard",
    "trusted_entries",
    "uncertain_alert",
    "validate",
]
