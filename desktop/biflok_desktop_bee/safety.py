"""The client-side SafetyGate: every `action.request` is decided here before it runs (06 §6.2).

This is a pure decision layer: no Qt, no portal, no platform call, no clock, no randomness.
`SafetyGate.decide()` takes the request (tool, args, `needs_confirmation`) and an
`ActionContext` that says what the world looks like right now — turn cancelled, screen locked,
app paused, the focused window, the overlay rectangle, how many actions already ran — and
returns a `Decision`: refused with a reason, allowed outright, or allowed after the user
confirms. Nothing in this module sends input; `input.InputController` does that, and only for a
decision that came back `ok`.

Refuse (06 §6.2, in this order, first match wins)
-------------------------------------------------
1. the turn is cancelled, the screen is locked, or the app is paused;
2. the active window is on the privacy blocklist (06 §6.3: window classes and title regexes,
   defaults below, user-extendable through `config.privacy_window_classes` /
   `config.privacy_title_patterns`);
3. the tool is not one the client runs, or "Let it drive" is off and the tool acts;
4. a target point is inside the overlay rectangle, or outside the frame's content rectangle
   (the letterbox — the bars are not screen);
5. `desktop.key` names a key off the allow-list or a combo on the refuse-list (04 §4.2.2);
6. `desktop.type` / `desktop.type_submit` text looks like a secret, or the focused window title
   looks like a password, sign-in or payment form.

Confirm (06 §6.2, also in order)
--------------------------------
`desktop.type_submit`, then a `desktop.key` that holds `Return` after a `type` in the same turn
in a browser/mail/chat window, then the single "15 steps" question of a turn, then the server's
own `needs_confirmation`.

Data handling (06 §6.5): the decision never quotes the typed text or the frame. Reasons are
fixed strings, so a refusal cannot echo a secret back to the model or into a log.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from .config import (
    DEFAULT_CONFIRM_TYPE_CLASSES,
    DEFAULT_PRIVACY_TITLE_PATTERNS,
    DEFAULT_PRIVACY_WINDOW_CLASSES,
    Config,
)
from .input import KEYSYM_RETURN, KeyCombo, RefusedComboError, UnknownKeyError, parse_combo
from .launcher import LaunchError, check_target
from .platform.base import FRAME_HEIGHT, FRAME_WIDTH, Rect, WindowInfo

#: 06 §6.3 defaults: password managers, keyrings and polkit agents (class matched
#: case-insensitively; a trailing `*` makes it a prefix match, so `pinentry*` covers
#: `pinentry-gnome3` and friends). `config.py` owns the list — the settings window shows it —
#: and these names are what this module and its tests use.
PRIVACY_WINDOW_CLASSES: tuple[str, ...] = DEFAULT_PRIVACY_WINDOW_CLASSES

#: 06 §6.3 defaults: a window that says it is a private browsing window.
PRIVACY_TITLE_PATTERNS: tuple[str, ...] = DEFAULT_PRIVACY_TITLE_PATTERNS

#: 06 §6.2: the window classes where a `Return` after a `type` sends the text somewhere. The
#: user's own list is `config.confirm_type_classes`; this is the default it starts from.
DEFAULT_SUBMIT_WINDOW_CLASSES: tuple[str, ...] = DEFAULT_CONFIRM_TYPE_CLASSES

#: 06 §6.2: the focused window title that means "this is a credential or payment form".
PASSWORD_TITLE_PATTERN = re.compile(
    r"password|passwort|adgangskode|sign in|log ?in|2fa|verification|bank|betaling|payment"
    r"|checkout",
    re.IGNORECASE,
)

#: 06 §6.2: "It has taken 15 steps — continue?", asked once per turn.
STEP_PROMPT_AFTER = 15

# -- Reasons (fixed strings, never built from the request) --------------------------------

REASON_CANCELLED = "the turn was cancelled"
REASON_SCREEN_LOCKED = "the screen is locked"
REASON_PAUSED = "Desktop Bee is paused"
REASON_PRIVATE_CLASS = "the active window is on the privacy blocklist"
REASON_PRIVATE_TITLE = "the active window says it is a private window"
REASON_UNKNOWN_TOOL = "the client does not run this tool"
REASON_ACTIONS_OFF = "Let it drive is off"
REASON_NO_TARGET = "the action has no usable target point"
REASON_OVERLAY = "the target point is inside the Desktop Bee overlay"
REASON_OUTSIDE_CONTENT = "the target point is outside the visible screen area"
REASON_NO_KEYS = "the action has no key combo"
REASON_KEY_UNKNOWN = "the key is not on the allow-list"
REASON_KEY_REFUSED = "the key combo is refused"
REASON_NO_TEXT = "the action has no text"
REASON_OPEN_TARGET = "only an installed program's name or an http(s) web address can be opened"
REASON_SECRET = "the text looks like a secret (a credential, card number or code)"
REASON_PASSWORD_WINDOW = "the focused window looks like a password, sign-in or payment form"
REASON_OWN_WINDOW = (
    "Desktop Bee's own overlay has the keyboard; click inside the target window first"
)

#: Window classes that are Desktop Bee itself. Keys typed while one of these has focus would
#: land in the overlay's own controls (a space toggles "Let it drive"), never in the target.
OWN_WINDOW_CLASSES: frozenset[str] = frozenset(
    {"org.biflok.desktopbee", "biflok-desktop-bee", "biflok_desktop_bee"}
)
#: Every Desktop Bee window title starts with this (the overlay is "Desktop Bee — overlay").
OWN_WINDOW_TITLE_PREFIX = "Desktop Bee"

#: What the confirm card says. The user sees one of these, not the model's reasoning alone.
CONFIRM_SERVER = "Biflok asked you to confirm this action"
CONFIRM_TYPE_SUBMIT = "this types the text and then presses Return"
CONFIRM_RETURN_AFTER_TYPE = "this Return would send what was just typed"
CONFIRM_STEPS = "It has taken {count} steps — continue?"

# -- Tools (02's `desktop.*` table) ------------------------------------------------------

#: Acting tools that need a target point, with the argument names of every point they use.
POINT_TOOLS: dict[str, tuple[tuple[str, str], ...]] = {
    "desktop.click": (("x", "y"),),
    "desktop.move": (("x", "y"),),
    "desktop.scroll": (("x", "y"),),
    "desktop.drag": (("x1", "y1"), ("x2", "y2")),
}

#: Acting tools that press keys.
KEY_TOOLS: frozenset[str] = frozenset({"desktop.key"})

#: Acting tools that type text.
TEXT_TOOLS: frozenset[str] = frozenset({"desktop.type", "desktop.type_submit"})

#: Acting tools that start a program or open a web page (`launcher.py` bounds what they open).
OPEN_TOOLS: frozenset[str] = frozenset({"desktop.open"})

#: Tools that touch nothing on the desktop: no window, no point, no key, no text.
PASSIVE_TOOLS: frozenset[str] = frozenset(
    {"desktop.look", "desktop.wait", "desktop.ask_user", "desktop.done"}
)

# -- Secret patterns (06 §6.2 item 5) ----------------------------------------------------
#
# The provider-key shapes are the ones the server already refuses (`hive/schema.py`
# SECRET_PATTERNS, `api_tokens.py` for our own tokens); the rest are the shapes 06 adds.

SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("a private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("a Biflok token", re.compile(r"\brtn_[A-Za-z0-9_-]{8,}")),
    ("an API key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}")),
    ("an API key", re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{20,}")),
    ("an API key", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}")),
    ("an API key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("an API key", re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")),
    ("an API key", re.compile(r"(?i:Bearer)\s+[A-Za-z0-9_.-]{24,}")),
    ("an API key", re.compile(r"__HA_TOKEN_[0-9a-f]{8}__")),
    (
        "an API key",
        re.compile(
            r"(?i)\b(?:password|passwd|secret|api[_-]?key|access[_-]?token|auth[_-]?token)"
            r"\b\s*[:=]\s*[\"']?[^\s\"']{6,}"
        ),
    ),
)

#: 13–19 digits, optionally grouped with single spaces or hyphens (a card number).
_CARD_CANDIDATE = re.compile(r"(?<![0-9])(?:[0-9][ -]?){12,18}[0-9](?![0-9])")

#: An IBAN is 2 letters, 2 check digits and 11–30 alphanumerics (ISO 13616: 15–34 chars).
_IBAN = re.compile(r"\b[A-Z]{2}[0-9]{2}[A-Z0-9]{11,30}\b")

#: A text that is nothing but a one-time code: 6–8 digits and nothing else.
_OTP_ONLY = re.compile(r"[0-9]{6,8}")

_WHITESPACE = re.compile(r"\s+")


# -- Decisions ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ActionContext:
    """What the gate needs to know about the world for one decision.

    The caller builds it from its own state (`SessionController`), so the gate stays a pure
    function of its inputs. The three counters are the caller's: increment
    `actions_this_turn` after an action really ran, set `typed_this_turn` after a
    `desktop.type`/`desktop.type_submit` ran, and set `step_prompted` once the 15-step card has
    been shown in this turn.

    `allow_actions` is the overlay's "Let it drive", and it fails closed: it is off unless the
    caller says it is on, because 06 §6.1 says driving is off by default every session.
    """

    cancelled: bool = False
    screen_locked: bool = False
    paused: bool = False
    allow_actions: bool = False
    active_window: WindowInfo | None = None
    overlay_rect: Rect | None = None
    content_rect: Rect | None = None
    actions_this_turn: int = 0
    typed_this_turn: bool = False
    step_prompted: bool = False


@dataclass(frozen=True, slots=True)
class Decision:
    """The verdict for one action: refused, allowed, or allowed after confirmation."""

    tool: str
    ok: bool
    reason: str | None = None
    confirmation: str | None = None
    step_prompt: bool = False

    @property
    def refused(self) -> bool:
        """True when the action must not run."""
        return not self.ok

    @property
    def needs_confirmation(self) -> bool:
        """True when the action may run only after the user said yes on the confirm card."""
        return self.ok and self.confirmation is not None


def is_own_window(window: WindowInfo | None) -> bool:
    """Whether `window` is Desktop Bee's own overlay (or another of its windows)."""
    return _is_own_window(window)


def _is_own_window(window: Any) -> bool:
    """True when the focused window is Desktop Bee's own (by window class)."""
    if window is None:
        return False
    app = window.get("app") if isinstance(window, Mapping) else getattr(window, "app", None)
    title = window.get("title") if isinstance(window, Mapping) else getattr(window, "title", None)
    if isinstance(app, str) and app.strip().casefold() in OWN_WINDOW_CLASSES:
        return True
    return isinstance(title, str) and title.strip().startswith(OWN_WINDOW_TITLE_PREFIX)


def _refused(tool: str, reason: str) -> Decision:
    return Decision(tool=tool, ok=False, reason=reason)


def _allowed(tool: str, confirmation: str | None = None, *, step_prompt: bool = False) -> Decision:
    return Decision(tool=tool, ok=True, confirmation=confirmation, step_prompt=step_prompt)


# -- Secret detection --------------------------------------------------------------------


def luhn_valid(digits: str) -> bool:
    """The Luhn check digit test a card-like number has to pass (06 §6.2)."""
    if not digits or not digits.isascii() or not digits.isdigit():
        raise ValueError("luhn_valid() takes ASCII digits only")
    total = 0
    for index, character in enumerate(reversed(digits)):
        value = int(character)
        if index % 2 == 1:
            value *= 2
            if value > 9:
                value -= 9
        total += value
    return total % 10 == 0


def card_number_in(text: str) -> str | None:
    """The first 13–19 digit, Luhn-valid, card-like number in `text`, or None."""
    for match in _CARD_CANDIDATE.finditer(text):
        digits = re.sub(r"[ -]", "", match.group())
        if 13 <= len(digits) <= 19 and luhn_valid(digits):
            return digits
    return None


def secret_kind(text: str) -> str | None:
    """What kind of secret `text` holds, or None when it looks ordinary.

    Used by the gate (which reports only `REASON_SECRET`) and by the tests, so the table can say
    which pattern fired without the refusal having to describe the text.

    The provider-key and assignment patterns are tried first, then the card number (Luhn), then
    an IBAN, then a text that is nothing but a one-time code. The IBAN check runs on a copy with
    the whitespace removed and, again, upper-cased, so a grouped or lower-case IBAN is caught
    too; the cost is that an unusual run of text can look like an IBAN, and a refusal is the safe
    direction for a false positive.
    """
    if not isinstance(text, str) or not text.strip():
        return None
    for kind, pattern in SECRET_PATTERNS:
        if pattern.search(text):
            return kind
    if card_number_in(text) is not None:
        return "a card number"
    compact = _WHITESPACE.sub("", text)
    for candidate in (compact, compact.upper()):
        if _IBAN.search(candidate):
            return "an IBAN"
    if _OTP_ONLY.fullmatch(text.strip()):
        return "a one-time code"
    return None


def looks_like_secret(text: str) -> bool:
    """True when `text` matches one of the secret patterns of 06 §6.2."""
    return secret_kind(text) is not None


# -- Privacy blocklist (06 §6.3) ----------------------------------------------------------


def _class_matches(pattern: str, window_class: str) -> bool:
    """Case-insensitive match; a trailing `*` makes the pattern a prefix match."""
    wanted = pattern.strip().lower()
    have = window_class.strip().lower()
    if wanted.endswith("*"):
        return have.startswith(wanted[:-1])
    return wanted == have


def _compile(pattern: str) -> re.Pattern[str]:
    try:
        return re.compile(pattern)
    except re.error as exc:
        raise ValueError(f"invalid privacy title pattern {pattern!r}: {exc}") from exc


class PrivacyBlocklist:
    """The windows the bee must not look at or act on (06 §6.3).

    Defaults are 06 §6.3's; a user's own classes and title regexes are *added* to them (a
    private window that was blocked by default stays blocked when the user adds more). Title
    patterns are used as written, so a user pattern is case-sensitive unless it starts with
    `(?i)` like the defaults. A pattern that does not compile fails here, at construction,
    instead of failing open while a private window is on screen.
    """

    __slots__ = ("_classes", "_title_patterns")

    def __init__(
        self,
        *,
        classes: Iterable[str] = PRIVACY_WINDOW_CLASSES,
        title_patterns: Iterable[str] = PRIVACY_TITLE_PATTERNS,
    ) -> None:
        self._classes = tuple(classes)
        self._title_patterns = tuple(title_patterns)
        for pattern in self._title_patterns:
            _compile(pattern)

    @classmethod
    def from_config(cls, config: Config | None) -> PrivacyBlocklist:
        """06 §6.3's defaults plus whatever the user added in `config.toml`."""
        if config is None:
            return cls()
        return cls(
            classes=_merge(PRIVACY_WINDOW_CLASSES, config.privacy_window_classes),
            title_patterns=_merge(PRIVACY_TITLE_PATTERNS, config.privacy_title_patterns),
        )

    @property
    def classes(self) -> tuple[str, ...]:
        """The window classes that are always private."""
        return self._classes

    @property
    def title_patterns(self) -> tuple[str, ...]:
        """The title regexes that make a window private."""
        return self._title_patterns

    def matches(self, window: WindowInfo | None) -> bool:
        """True when this window is private and must not be looked at or acted on."""
        return self.reason(window) is not None

    def reason(self, window: WindowInfo | None) -> str | None:
        """Why this window is private, or None when it is not."""
        if window is None:
            return None
        for pattern in self._classes:
            if _class_matches(pattern, window.app or ""):
                return REASON_PRIVATE_CLASS
        for pattern in self._title_patterns:
            if _compile(pattern).search(window.title or ""):
                return REASON_PRIVATE_TITLE
        return None


#: The blocklist as shipped, for callers that have no config object (capture, observer).
DEFAULT_BLOCKLIST = PrivacyBlocklist()


def is_blocklisted_window(window: WindowInfo | None, config: Config | None = None) -> bool:
    """Whether this window is private (06 §6.3) — the question capture and the observer ask."""
    if config is None:
        return DEFAULT_BLOCKLIST.matches(window)
    return PrivacyBlocklist.from_config(config).matches(window)


def _merge(defaults: Iterable[str], extra: Iterable[str]) -> tuple[str, ...]:
    merged = list(defaults)
    for item in extra:
        if item not in merged:
            merged.append(item)
    return tuple(merged)


# -- The gate ----------------------------------------------------------------------------


class SafetyGate:
    """Decides whether one action may run (06 §6.2). Pure: no Qt, no platform, no I/O."""

    def __init__(
        self,
        *,
        config: Config | None = None,
        blocklist: PrivacyBlocklist | None = None,
        submit_window_classes: Iterable[str] | None = None,
        step_prompt_after: int = STEP_PROMPT_AFTER,
        confirm_actions: bool | None = None,
    ) -> None:
        # Whether a driving bee still asks on the confirm card (config `confirm_actions`).
        # A gate built without a config keeps asking: the safe direction for a bare gate.
        if confirm_actions is None:
            confirm_actions = bool(config.confirm_actions) if config is not None else True
        self.confirm_actions = bool(confirm_actions)
        self.blocklist = (
            PrivacyBlocklist.from_config(config) if blocklist is None else blocklist
        )
        if submit_window_classes is None:
            configured = getattr(config, "confirm_type_classes", None) if config else None
            submit_window_classes = configured or DEFAULT_SUBMIT_WINDOW_CLASSES
        self.submit_window_classes = frozenset(
            window_class.strip().lower() for window_class in submit_window_classes
        )
        if int(step_prompt_after) < 1:
            raise ValueError(f"step_prompt_after must be at least 1, not {step_prompt_after}")
        self.step_prompt_after = int(step_prompt_after)

    # -- Entry points ------------------------------------------------------------------

    def decide(
        self,
        tool: str,
        args: Mapping[str, Any] | None = None,
        *,
        needs_confirmation: bool = False,
        context: ActionContext,
    ) -> Decision:
        """Decide one action. `context` says what the world looks like; nothing else is read."""
        if not isinstance(tool, str) or not tool:
            return _refused(str(tool), REASON_UNKNOWN_TOOL)

        # 1. The turn and the app.
        if context.cancelled:
            return _refused(tool, REASON_CANCELLED)
        if context.screen_locked:
            return _refused(tool, REASON_SCREEN_LOCKED)
        if context.paused:
            return _refused(tool, REASON_PAUSED)

        # 2. A private window is never acted on.
        private_reason = self.blocklist.reason(context.active_window)
        if private_reason is not None:
            return _refused(tool, private_reason)

        # 3. Only known tools run, and only acting tools when "Let it drive" is on.
        known = (
            tool in POINT_TOOLS
            or tool in KEY_TOOLS
            or tool in TEXT_TOOLS
            or tool in OPEN_TOOLS
            or tool in PASSIVE_TOOLS
        )
        if not known:
            return _refused(tool, REASON_UNKNOWN_TOOL)
        if tool not in PASSIVE_TOOLS and not context.allow_actions:
            return _refused(tool, REASON_ACTIONS_OFF)

        arguments: Mapping[str, Any] = args or {}

        # 4. Points.
        for pair in POINT_TOOLS.get(tool, ()):
            point = _point(arguments, *pair)
            if point is None:
                return _refused(tool, REASON_NO_TARGET)
            outside = self._point_refusal(point, context)
            if outside is not None:
                return _refused(tool, outside)

        # 5. Keys and text never go to Desktop Bee's own window.
        if (tool in KEY_TOOLS or tool in TEXT_TOOLS) and _is_own_window(context.active_window):
            return _refused(tool, REASON_OWN_WINDOW)

        # 5b. Keys.
        combo: KeyCombo | None = None
        if tool in KEY_TOOLS:
            keys = arguments.get("keys")
            if not isinstance(keys, str) or not keys.strip():
                return _refused(tool, REASON_NO_KEYS)
            try:
                combo = parse_combo(keys)
            except RefusedComboError:
                return _refused(tool, REASON_KEY_REFUSED)
            except UnknownKeyError:
                return _refused(tool, REASON_KEY_UNKNOWN)

        # 6. Typed text.
        if tool in TEXT_TOOLS:
            text = arguments.get("text")
            if not isinstance(text, str):
                return _refused(tool, REASON_NO_TEXT)
            if looks_like_secret(text):
                return _refused(tool, REASON_SECRET)
            if self._password_window(context.active_window):
                return _refused(tool, REASON_PASSWORD_WINDOW)

        # 7. Opening: a program's name or an http(s) address, nothing else.
        if tool in OPEN_TOOLS:
            try:
                check_target(arguments.get("target"))
            except LaunchError:
                return _refused(tool, REASON_OPEN_TARGET)

        # Confirmations, in the order 06 §6.2 lists them. With `confirm_actions` off, "Let it
        # drive" is the user's yes to all of them; every refusal above still holds.
        if not self.confirm_actions:
            return _allowed(tool)
        if tool == "desktop.type_submit":
            return _allowed(tool, CONFIRM_TYPE_SUBMIT)
        if (
            combo is not None
            and KEYSYM_RETURN in combo.keysyms
            and context.typed_this_turn
            and self._submit_window(context.active_window)
        ):
            return _allowed(tool, CONFIRM_RETURN_AFTER_TYPE)
        if (
            context.actions_this_turn >= self.step_prompt_after
            and not context.step_prompted
        ):
            return _allowed(
                tool, CONFIRM_STEPS.format(count=self.step_prompt_after), step_prompt=True
            )
        if needs_confirmation:
            return _allowed(tool, CONFIRM_SERVER)
        return _allowed(tool)

    def decide_request(self, request: Any, *, context: ActionContext) -> Decision:
        """`decide()` for a protocol `action.request` (anything with tool/args/needs_confirmation)."""
        return self.decide(
            getattr(request, "tool", ""),
            getattr(request, "args", None),
            needs_confirmation=bool(getattr(request, "needs_confirmation", False)),
            context=context,
        )

    def is_private(self, window: WindowInfo | None) -> bool:
        """Whether this window is private (06 §6.3), for capture and the observer too."""
        return self.blocklist.matches(window)

    # -- Internals ---------------------------------------------------------------------

    def _point_refusal(self, point: tuple[float, float], context: ActionContext) -> str | None:
        x, y = point
        if context.overlay_rect is not None and context.overlay_rect.contains(x, y):
            return REASON_OVERLAY
        content = context.content_rect
        if content is None:
            content = Rect(0.0, 0.0, float(FRAME_WIDTH), float(FRAME_HEIGHT))
        if not content.contains(x, y):
            return REASON_OUTSIDE_CONTENT
        return None

    def _submit_window(self, window: WindowInfo | None) -> bool:
        return window is not None and (
            (window.app or "").strip().lower() in self.submit_window_classes
        )

    @staticmethod
    def _password_window(window: WindowInfo | None) -> bool:
        return window is not None and PASSWORD_TITLE_PATTERN.search(window.title or "") is not None


def _point(arguments: Mapping[str, Any], x_key: str, y_key: str) -> tuple[float, float] | None:
    """The point in the args, or None when it is missing or not two finite numbers."""
    values: list[float] = []
    for name in (x_key, y_key):
        value = arguments.get(name)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        number = float(value)
        if not math.isfinite(number):
            return None
        values.append(number)
    return values[0], values[1]


__all__ = [
    "is_own_window",
    "CONFIRM_RETURN_AFTER_TYPE",
    "CONFIRM_SERVER",
    "CONFIRM_STEPS",
    "CONFIRM_TYPE_SUBMIT",
    "DEFAULT_BLOCKLIST",
    "DEFAULT_SUBMIT_WINDOW_CLASSES",
    "KEY_TOOLS",
    "OPEN_TOOLS",
    "PASSIVE_TOOLS",
    "PASSWORD_TITLE_PATTERN",
    "POINT_TOOLS",
    "PRIVACY_TITLE_PATTERNS",
    "PRIVACY_WINDOW_CLASSES",
    "OWN_WINDOW_CLASSES",
    "REASON_ACTIONS_OFF",
    "REASON_OWN_WINDOW",
    "REASON_CANCELLED",
    "REASON_KEY_REFUSED",
    "REASON_KEY_UNKNOWN",
    "REASON_NO_KEYS",
    "REASON_NO_TARGET",
    "REASON_NO_TEXT",
    "REASON_OUTSIDE_CONTENT",
    "REASON_OVERLAY",
    "REASON_PASSWORD_WINDOW",
    "REASON_PAUSED",
    "REASON_PRIVATE_CLASS",
    "REASON_PRIVATE_TITLE",
    "REASON_SCREEN_LOCKED",
    "REASON_SECRET",
    "REASON_UNKNOWN_TOOL",
    "SECRET_PATTERNS",
    "STEP_PROMPT_AFTER",
    "REASON_OPEN_TARGET",
    "TEXT_TOOLS",
    "ActionContext",
    "Decision",
    "PrivacyBlocklist",
    "SafetyGate",
    "card_number_in",
    "is_blocklisted_window",
    "looks_like_secret",
    "luhn_valid",
    "secret_kind",
]
