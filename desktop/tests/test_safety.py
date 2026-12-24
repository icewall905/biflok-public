"""The SafetyGate: every refuse rule and every confirm rule of 06 §6.2, table-driven (DB-17).

The gate is a pure decision layer — no Qt, no platform call, no clock — so each table row is just
"this action, in this world, gets this verdict". The tables cover each numbered rule of 06 §6.2
and §6.3: turn state, the privacy blocklist by class and by title, overlay and content-rectangle
checks, the key allow/refuse lists, the secret patterns (API keys, `rtn_…`, private keys, Luhn
card numbers, IBANs, OTP-only texts), the password/sign-in window titles, and the four
confirmation rules.
"""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from biflok_desktop_bee import safety
from biflok_desktop_bee.config import Config
from biflok_desktop_bee.platform.base import FRAME_HEIGHT, FRAME_WIDTH, Rect, WindowInfo
from biflok_desktop_bee.protocol import ActionRequest
from biflok_desktop_bee.safety import (
    CONFIRM_RETURN_AFTER_TYPE,
    CONFIRM_SERVER,
    CONFIRM_TYPE_SUBMIT,
    DEFAULT_SUBMIT_WINDOW_CLASSES,
    PRIVACY_TITLE_PATTERNS,
    PRIVACY_WINDOW_CLASSES,
    REASON_ACTIONS_OFF,
    REASON_CANCELLED,
    REASON_KEY_REFUSED,
    REASON_KEY_UNKNOWN,
    REASON_NO_KEYS,
    REASON_NO_TARGET,
    REASON_NO_TEXT,
    REASON_OUTSIDE_CONTENT,
    REASON_OVERLAY,
    REASON_PASSWORD_WINDOW,
    REASON_PAUSED,
    REASON_PRIVATE_CLASS,
    REASON_PRIVATE_TITLE,
    REASON_SCREEN_LOCKED,
    REASON_SECRET,
    REASON_UNKNOWN_TOOL,
    STEP_PROMPT_AFTER,
    ActionContext,
    PrivacyBlocklist,
    SafetyGate,
    card_number_in,
    is_blocklisted_window,
    looks_like_secret,
    luhn_valid,
    secret_kind,
)

# -- Harness ------------------------------------------------------------------------------

#: The whole frame, 16:9, with the pointer nowhere near the overlay.
CENTRE = {"x": 640, "y": 360}

#: The fake platform's overlay rectangle (`platform/fake.py`).
FAKE_OVERLAY = Rect(x=880.0, y=180.0, w=380.0, h=520.0)

KATE = WindowInfo(app="org.kde.kate", title="Untitled — Kate")
FIREFOX = WindowInfo(app="firefox", title="Biflok")
KEEPASS = WindowInfo(app="org.keepassxc.KeePassXC", title="KeePassXC")


def decide(tool, args=None, *, needs_confirmation=False, allow_actions=True, **context):
    """Decide one action in the world the keyword arguments describe.

    "Let it drive" is on unless a row says otherwise: `ActionContext` itself defaults to off
    (06 §6.1), and `test_acting_is_off_until_the_caller_says_the_toggle_is_on` pins that.
    """
    return SafetyGate().decide(
        tool,
        args,
        needs_confirmation=needs_confirmation,
        context=ActionContext(allow_actions=allow_actions, **context),
    )


def assert_refused(decision, reason):
    assert decision.ok is False
    assert decision.refused is True
    assert decision.reason == reason


def assert_allowed(decision):
    assert decision.ok is True
    assert decision.refused is False
    assert decision.reason is None
    assert decision.confirmation is None
    assert decision.needs_confirmation is False


def assert_confirmed(decision, text):
    assert decision.ok is True
    assert decision.reason is None
    assert decision.confirmation == text
    assert decision.needs_confirmation is True


# -- Refuse rule 1: turn cancelled, screen locked, app paused (06 §6.1) -------------------

REFUSE_STATE_TABLE = [
    ("desktop.click", CENTRE, {"cancelled": True}, REASON_CANCELLED),
    ("desktop.move", CENTRE, {"cancelled": True}, REASON_CANCELLED),
    ("desktop.key", {"keys": "Return"}, {"cancelled": True}, REASON_CANCELLED),
    ("desktop.type", {"text": "hello"}, {"cancelled": True}, REASON_CANCELLED),
    ("desktop.type_submit", {"text": "hello"}, {"cancelled": True}, REASON_CANCELLED),
    ("desktop.look", None, {"cancelled": True}, REASON_CANCELLED),
    ("desktop.done", {"summary": "all done"}, {"cancelled": True}, REASON_CANCELLED),
    ("desktop.click", CENTRE, {"screen_locked": True}, REASON_SCREEN_LOCKED),
    ("desktop.type", {"text": "hello"}, {"screen_locked": True}, REASON_SCREEN_LOCKED),
    ("desktop.click", CENTRE, {"paused": True}, REASON_PAUSED),
    ("desktop.key", {"keys": "ctrl+l"}, {"paused": True}, REASON_PAUSED),
    # a locked screen outranks "paused"; cancelled outranks both
    ("desktop.click", CENTRE, {"screen_locked": True, "paused": True}, REASON_SCREEN_LOCKED),
    (
        "desktop.click",
        CENTRE,
        {"cancelled": True, "screen_locked": True, "paused": True},
        REASON_CANCELLED,
    ),
]


@pytest.mark.parametrize(("tool", "args", "context", "reason"), REFUSE_STATE_TABLE)
def test_the_turn_state_is_refused(tool, args, context, reason):
    assert_refused(decide(tool, args, **context), reason)


def test_a_cancelled_turn_refuses_every_tool_of_02():
    tools = {
        "desktop.look": None,
        "desktop.click": CENTRE,
        "desktop.move": CENTRE,
        "desktop.drag": {"x1": 10, "y1": 10, "x2": 20, "y2": 20},
        "desktop.scroll": {**CENTRE, "dx": 0, "dy": -2},
        "desktop.type": {"text": "hello"},
        "desktop.key": {"keys": "Return"},
        "desktop.type_submit": {"text": "hello"},
        "desktop.wait": {"seconds": 1},
        "desktop.ask_user": {"question": "which file?"},
        "desktop.done": {"summary": "done"},
    }

    for tool, args in tools.items():
        assert_refused(decide(tool, args, cancelled=True), REASON_CANCELLED)


# -- Refuse rule 2: the privacy blocklist (06 §6.3) ---------------------------------------


@pytest.mark.parametrize("window_class", PRIVACY_WINDOW_CLASSES)
def test_every_default_privacy_window_class_is_refused(window_class):
    window = WindowInfo(app=window_class.replace("*", "-gtk-3"))

    assert_refused(decide("desktop.click", CENTRE, active_window=window), REASON_PRIVATE_CLASS)


@pytest.mark.parametrize(
    "window_class",
    [
        "org.keepassxc.KeePassXC",
        "org.KeePassXC.keePassXC",  # class matching is case-insensitive
        "1password",
        "bitwarden",
        "ksecretd",
        "org.kde.kwalletmanager5",
        "pinentry-qt",
        "pinentry-gnome3",
        "pinentry",
    ],
)
def test_blocked_classes_by_spelling(window_class):
    window = WindowInfo(app=window_class)

    assert_refused(decide("desktop.type", {"text": "hello"}, active_window=window),
                   REASON_PRIVATE_CLASS)


@pytest.mark.parametrize(
    "title",
    [
        "Private Browsing — Mozilla Firefox",
        "New Incognito tab",
        "InPrivate — Microsoft Edge",
        "something PRIVATE BROWSING",
    ],
)
def test_a_private_browsing_title_is_refused(title):
    window = WindowInfo(app="firefox", title=title)

    assert_refused(decide("desktop.click", CENTRE, active_window=window), REASON_PRIVATE_TITLE)


@pytest.mark.parametrize(
    "window",
    [
        None,
        KATE,
        WindowInfo(app="org.kde.dolphin", title="Home — Dolphin"),
        WindowInfo(app="", title=""),
        WindowInfo(app="firefox", title="Biflok — a normal tab"),
    ],
)
def test_an_ordinary_window_is_not_private(window):
    assert safety.DEFAULT_BLOCKLIST.matches(window) is False
    assert is_blocklisted_window(window) is False


def test_the_blocklist_defaults_are_the_ones_06_lists():
    assert PRIVACY_WINDOW_CLASSES == (
        "org.keepassxc.KeePassXC",
        "1password",
        "bitwarden",
        "org.kde.kwalletmanager5",
        "org.kde.kwalletmanager",
        "polkit-kde-authentication-agent-1",
        "org.kde.polkit-kde-authentication-agent-1",
        "pinentry*",
        "ksecretd",
    )
    assert PRIVACY_TITLE_PATTERNS == ("(?i)private browsing|incognito|inprivate",)


def test_the_user_can_add_classes_and_titles_and_the_defaults_stay():
    config = Config(
        privacy_window_classes=("org.kde.spectacle",),
        privacy_title_patterns=("(?i)my secret vault",),
    )
    blocklist = PrivacyBlocklist.from_config(config)

    assert blocklist.matches(WindowInfo(app="org.kde.spectacle")) is True
    assert blocklist.matches(WindowInfo(app="x", title="My Secret Vault")) is True
    assert blocklist.matches(KEEPASS) is True  # a default is still there
    assert blocklist.matches(WindowInfo(app="x", title="Incognito")) is True
    assert is_blocklisted_window(WindowInfo(app="org.kde.spectacle"), config) is True
    assert is_blocklisted_window(KATE, config) is False
    assert blocklist.classes[0] == PRIVACY_WINDOW_CLASSES[0]


def test_a_user_title_pattern_is_used_as_written():
    blocklist = PrivacyBlocklist.from_config(Config(privacy_title_patterns=("Vault",)))

    assert blocklist.matches(WindowInfo(app="x", title="Vault")) is True
    assert blocklist.matches(WindowInfo(app="x", title="vault")) is False


def test_a_title_pattern_that_does_not_compile_fails_at_construction():
    with pytest.raises(ValueError):
        PrivacyBlocklist(title_patterns=("(unclosed",))


def test_the_gate_reads_the_blocklist_from_the_config():
    gate = SafetyGate(config=Config(privacy_window_classes=("org.kde.spectacle",)))

    assert gate.is_private(WindowInfo(app="org.kde.spectacle")) is True
    assert gate.is_private(KEEPASS) is True
    assert gate.is_private(KATE) is False


def test_the_blocklist_reason_names_the_class_or_the_title():
    assert safety.DEFAULT_BLOCKLIST.reason(KEEPASS) == REASON_PRIVATE_CLASS
    assert (
        safety.DEFAULT_BLOCKLIST.reason(WindowInfo(app="firefox", title="incognito"))
        == REASON_PRIVATE_TITLE
    )
    assert safety.DEFAULT_BLOCKLIST.reason(KATE) is None


# -- Refuse rule 3: unknown tools and "Let it drive" off ----------------------------------


@pytest.mark.parametrize(
    "tool",
    ["desktop.fly", "shell.exec", "", "desktop.", "desktop.CLICK", None, 7],
)
def test_a_tool_the_client_does_not_run_is_refused(tool):
    assert_refused(decide(tool, CENTRE), REASON_UNKNOWN_TOOL)


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("desktop.click", CENTRE),
        ("desktop.move", CENTRE),
        ("desktop.drag", {"x1": 10, "y1": 10, "x2": 20, "y2": 20}),
        ("desktop.scroll", {**CENTRE, "dx": 0, "dy": 1}),
        ("desktop.key", {"keys": "Return"}),
        ("desktop.type", {"text": "hello"}),
        ("desktop.type_submit", {"text": "hello"}),
    ],
)
def test_with_let_it_drive_off_nothing_acts(tool, args):
    assert_refused(decide(tool, args, allow_actions=False), REASON_ACTIONS_OFF)


def test_acting_is_off_until_the_caller_says_the_toggle_is_on():
    # A bare ActionContext must not be read as "driving is allowed": fail closed (06 §6.1).
    assert ActionContext().allow_actions is False
    assert_refused(
        SafetyGate().decide("desktop.click", CENTRE, context=ActionContext()), REASON_ACTIONS_OFF
    )
    assert_allowed(
        SafetyGate().decide(
            "desktop.click", CENTRE, context=ActionContext(allow_actions=True)
        )
    )


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("desktop.look", None),
        ("desktop.wait", {"seconds": 1}),
        ("desktop.ask_user", {"question": "which file?"}),
        ("desktop.done", {"summary": "done"}),
    ],
)
def test_with_let_it_drive_off_the_tools_that_do_not_touch_the_desktop_still_run(tool, args):
    assert_allowed(decide(tool, args, allow_actions=False))


# -- Refuse rule 4: the overlay rectangle and the content rectangle (04 §4.2.3) -----------


@pytest.mark.parametrize(
    ("args", "context", "reason"),
    [
        # inside the overlay: the click would hit the bee's own card
        ({"x": 900, "y": 400}, {"overlay_rect": FAKE_OVERLAY}, REASON_OVERLAY),
        # its left/top edge is inside (Rect.contains is inclusive there)
        ({"x": 880, "y": 180}, {"overlay_rect": FAKE_OVERLAY}, REASON_OVERLAY),
        # its right/bottom edge is outside
        ({"x": 1260, "y": 700}, {"overlay_rect": FAKE_OVERLAY}, None),
        ({"x": 879, "y": 400}, {"overlay_rect": FAKE_OVERLAY}, None),
        # no known overlay: nothing to mask out (04 §4.2.4)
        ({"x": 900, "y": 400}, {}, None),
        # outside the whole frame
        ({"x": -1, "y": 400}, {}, REASON_OUTSIDE_CONTENT),
        ({"x": 640, "y": 720}, {}, REASON_OUTSIDE_CONTENT),
        ({"x": 1280, "y": 400}, {}, REASON_OUTSIDE_CONTENT),
        ({"x": 640, "y": 719}, {}, None),
        # in a letterbox bar of a 21:9 stream: not a pixel of the screen
        (
            {"x": 640, "y": 10},
            {"content_rect": Rect(0.0, 90.0, 1280.0, 540.0)},
            REASON_OUTSIDE_CONTENT,
        ),
        (
            {"x": 640, "y": 89},
            {"content_rect": Rect(0.0, 90.0, 1280.0, 540.0)},
            REASON_OUTSIDE_CONTENT,
        ),
        ({"x": 640, "y": 90}, {"content_rect": Rect(0.0, 90.0, 1280.0, 540.0)}, None),
        (
            {"x": 640, "y": 630},
            {"content_rect": Rect(0.0, 90.0, 1280.0, 540.0)},
            REASON_OUTSIDE_CONTENT,
        ),
        # the overlay is checked before the content rectangle
        (
            {"x": 50, "y": 50},
            {
                "overlay_rect": Rect(0.0, 0.0, 100.0, 80.0),
                "content_rect": Rect(0.0, 90.0, 1280.0, 540.0),
            },
            REASON_OVERLAY,
        ),
    ],
)
def test_the_point_has_to_be_on_the_screen_and_out_of_the_overlay(args, context, reason):
    decision = decide("desktop.click", args, **context)

    if reason is None:
        assert_allowed(decision)
    else:
        assert_refused(decision, reason)


@pytest.mark.parametrize("tool", ["desktop.click", "desktop.move", "desktop.scroll"])
@pytest.mark.parametrize("args", [{}, {"x": 640}, {"y": 360}])
def test_a_point_tool_without_a_point_is_refused(tool, args):
    assert_refused(decide(tool, args), REASON_NO_TARGET)


@pytest.mark.parametrize(
    "args",
    [
        {"x": "640", "y": 360},
        {"x": None, "y": 360},
        {"x": True, "y": 360},
        {"x": float("nan"), "y": 360},
        {"x": float("inf"), "y": 360},
        {"x": [640], "y": 360},
    ],
)
def test_a_point_that_is_not_two_numbers_is_refused(args):
    assert_refused(decide("desktop.click", args), REASON_NO_TARGET)


def test_a_drag_checks_both_of_its_points():
    assert_allowed(decide("desktop.drag", {"x1": 100, "y1": 100, "x2": 200, "y2": 200}))
    assert_refused(
        decide("desktop.drag", {"x1": 900, "y1": 400, "x2": 200, "y2": 200},
               overlay_rect=FAKE_OVERLAY),
        REASON_OVERLAY,
    )
    assert_refused(
        decide("desktop.drag", {"x1": 100, "y1": 100, "x2": 900, "y2": 400},
               overlay_rect=FAKE_OVERLAY),
        REASON_OVERLAY,
    )
    assert_refused(decide("desktop.drag", {"x1": 100, "y1": 100}), REASON_NO_TARGET)


# -- Refuse rule 5: the key allow-list and the refuse-list (04 §4.2.2) --------------------


@pytest.mark.parametrize(
    ("keys", "reason"),
    [
        ("ctrl+alt+Delete", REASON_KEY_REFUSED),
        ("alt+ctrl+delete", REASON_KEY_REFUSED),
        ("shift+ctrl+alt+Delete", REASON_KEY_REFUSED),
        ("meta+l", REASON_KEY_REFUSED),
        ("ctrl+alt+Backspace", REASON_KEY_REFUSED),
        ("ctrl+alt+F1", REASON_KEY_REFUSED),
        ("ctrl+alt+F6", REASON_KEY_REFUSED),
        ("ctrl+alt+F12", REASON_KEY_REFUSED),
        ("ctrl+alt+del", REASON_KEY_UNKNOWN),
        ("ctrl+Insert", REASON_KEY_UNKNOWN),
        ("hyper+t", REASON_KEY_UNKNOWN),
        ("a+b", REASON_KEY_UNKNOWN),
        ("ctrl+ctrl+t", REASON_KEY_UNKNOWN),
        ("ctrl", REASON_KEY_UNKNOWN),
        ("", REASON_NO_KEYS),
        ("   ", REASON_NO_KEYS),
    ],
)
def test_desktop_key_refusals(keys, reason):
    assert_refused(decide("desktop.key", {"keys": keys}), reason)


@pytest.mark.parametrize("args", [{}, {"keys": None}, {"keys": 7}, {"key": "Return"}])
def test_desktop_key_without_keys_is_refused(args):
    assert_refused(decide("desktop.key", args), REASON_NO_KEYS)


@pytest.mark.parametrize(
    "keys",
    [
        "Return",
        "Escape",
        "Tab",
        "ctrl+l",
        "ctrl+shift+t",
        "alt+tab",
        "meta+Left",
        "ctrl+alt+t",
        "shift+Delete",
        "F5",
        "space",
        "PageDown",
        "ctrl+Home",
        "Home",
    ],
)
def test_an_allowed_combo_passes(keys):
    assert_allowed(decide("desktop.key", {"keys": keys}))


# -- Refuse rule 6a: secrets in typed text (06 §6.2) --------------------------------------


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        # API keys, as the server's own SECRET_PATTERNS see them
        ("sk-" + "a" * 32, "an API key"),
        ("ghp_" + "A" * 36, "an API key"),
        ("xoxb-1234567890-abcdef", "an API key"),
        ("AKIAIOSFODNN7EXAMPLE", "an API key"),
        (
            "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0."
            "dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U",
            "an API key",
        ),
        ("Authorization: Bearer abcdefghijklmnopqrstuvwxyz12", "an API key"),
        ("__HA_TOKEN_0123abcd__", "an API key"),
        ("password=hunter2", "an API key"),
        ("api_key: sk_live_abcdefgh", "an API key"),
        # our own token
        ("rtn_" + "b" * 43, "a Biflok token"),
        ("rtn_0123456789abcdef", "a Biflok token"),
        # a private key block
        ("-----BEGIN RSA PRIVATE KEY-----", "a private key"),
        ("-----BEGIN OPENSSH PRIVATE KEY-----", "a private key"),
        # card-like numbers that pass Luhn
        ("4242 4242 4242 4242", "a card number"),
        ("4242-4242-4242-4242", "a card number"),
        ("4242424242424242", "a card number"),
        ("4111111111111111", "a card number"),
        ("5555555555554444", "a card number"),
        ("378282246310005", "a card number"),
        ("6011111111111117", "a card number"),
        ("Pay with 4242 4242 4242 4242 please", "a card number"),
        # IBAN-like strings
        ("DK50004004401234", "an IBAN"),
        ("DK50 0040 4400 1234", "an IBAN"),
        ("dk50 0040 4400 1234", "an IBAN"),  # lower case, as a user might type it
        ("GB82WEST12345698765432", "an IBAN"),
        # OTP-only texts
        ("123456", "a one-time code"),
        ("1234567", "a one-time code"),
        ("12345678", "a one-time code"),
        (" 654321 ", "a one-time code"),
    ],
)
def test_a_secret_in_typed_text_is_recognised(text, kind):
    assert secret_kind(text) == kind
    assert looks_like_secret(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "Hej æøå 123",
        "hello world",
        "see you at 12:30",
        "call me on 12345678 90",  # not an OTP-only text
        "code 123456 is on the screen",  # a code inside a sentence is not an OTP-only text
        "12345",  # too short to be an OTP
        "123456789",  # too long to be an OTP
        "1234 5678 9012 3456",  # 16 digits, but the Luhn digit is wrong
        "123456789012",  # 12 digits: too short for a card
        "12345678901234567890123",  # 23 digits: too long for a card
        "DK5000",  # too short for an IBAN
        "",
        "   ",
    ],
)
def test_ordinary_text_is_not_a_secret(text):
    assert secret_kind(text) is None
    assert looks_like_secret(text) is False


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("4242 4242 4242 4242", "4242424242424242"),
        ("4242-4242-4242-4242", "4242424242424242"),
        ("4242424242424242", "4242424242424242"),
        ("378282246310005", "378282246310005"),
        ("1234 5678 9012 3456", None),
        ("0000 0000 0000 0000", "0000000000000000"),
        ("nothing here", None),
    ],
)
def test_card_number_in(text, expected):
    assert card_number_in(text) == expected


@pytest.mark.parametrize(
    ("digits", "valid"),
    [
        ("79927398713", True),  # the worked example on the Luhn article
        ("79927398710", False),
        ("4242424242424242", True),
        ("4242424242424243", False),
        ("5555555555554444", True),
        ("378282246310005", True),  # Amex: 15 digits
        ("6011111111111117", True),
        ("0000000000000000", True),
        ("0000000000000001", False),
        ("1", False),
    ],
)
def test_luhn(digits, valid):
    assert luhn_valid(digits) is valid


@pytest.mark.parametrize("digits", ["", "12a4", "٤٢٤٢"])
def test_luhn_takes_ascii_digits_only(digits):
    with pytest.raises(ValueError):
        luhn_valid(digits)


@pytest.mark.parametrize(
    "text",
    [
        "sk-" + "a" * 32,
        "rtn_" + "b" * 43,
        "-----BEGIN RSA PRIVATE KEY-----",
        "4242 4242 4242 4242",
        "DK50004004401234",
        "123456",
    ],
)
def test_the_secret_refusal_is_fixed_text_and_never_quotes_what_was_typed(text):
    decision = decide("desktop.type", {"text": text})

    assert_refused(decision, REASON_SECRET)
    assert text not in decision.reason


def test_a_secret_is_refused_for_type_submit_too():
    assert_refused(decide("desktop.type_submit", {"text": "4242 4242 4242 4242"}), REASON_SECRET)


# -- Refuse rule 6b: password, sign-in and payment window titles (06 §6.2) ----------------


@pytest.mark.parametrize(
    "title",
    [
        "Sign in — Firefox",
        "Log in to Biflok",
        "Login",
        "2FA verification",
        "Verification code",
        "Password required",
        "Passwort eingeben",
        "Adgangskode",
        "Bank — Danske Bank",
        "Betaling",
        "Payment details",
        "Checkout",
        "CHECKOUT",
    ],
)
def test_typing_into_a_credential_or_payment_window_is_refused(title):
    window = WindowInfo(app="firefox", title=title)

    assert_refused(
        decide("desktop.type", {"text": "hello"}, active_window=window), REASON_PASSWORD_WINDOW
    )
    assert_refused(
        decide("desktop.type_submit", {"text": "hello"}, active_window=window),
        REASON_PASSWORD_WINDOW,
    )


@pytest.mark.parametrize("title", ["Untitled — Kate", "Biflok — Hive", "Inbox (12)", ""])
def test_an_ordinary_title_is_a_fine_place_to_type(title):
    window = WindowInfo(app="org.kde.kate", title=title)

    assert_allowed(decide("desktop.type", {"text": "hello"}, active_window=window))
    assert_confirmed(
        decide("desktop.type_submit", {"text": "hello"}, active_window=window),
        CONFIRM_TYPE_SUBMIT,
    )


def test_the_password_title_rule_only_applies_to_typed_text():
    # A click in a sign-in window is not what 06 §6.2 rule 5 refuses; only typing is.
    window = WindowInfo(app="firefox", title="Sign in — Firefox")

    assert_allowed(decide("desktop.click", CENTRE, active_window=window))
    assert_allowed(decide("desktop.key", {"keys": "Return"}, active_window=window))


def test_a_secret_outranks_the_password_window():
    window = WindowInfo(app="firefox", title="Sign in — Firefox")

    assert_refused(
        decide("desktop.type", {"text": "4242 4242 4242 4242"}, active_window=window),
        REASON_SECRET,
    )


@pytest.mark.parametrize("args", [{}, {"text": None}, {"text": 7}, {"text": ["hello"]}])
def test_a_type_tool_without_text_is_refused(args):
    assert_refused(decide("desktop.type", args), REASON_NO_TEXT)


# -- Refuse precedence --------------------------------------------------------------------


def test_the_first_matching_refusal_wins():
    # cancelled outranks a private window, a private window outranks the point checks
    assert_refused(decide("desktop.click", CENTRE, cancelled=True, active_window=KEEPASS),
                   REASON_CANCELLED)
    assert_refused(
        decide("desktop.click", {"x": 900, "y": 400}, active_window=KEEPASS,
               overlay_rect=FAKE_OVERLAY),
        REASON_PRIVATE_CLASS,
    )
    # "Let it drive" off outranks the point checks
    assert_refused(
        decide("desktop.click", {"x": 900, "y": 400}, allow_actions=False,
               overlay_rect=FAKE_OVERLAY),
        REASON_ACTIONS_OFF,
    )


def test_no_refusal_carries_a_confirmation():
    decision = decide("desktop.type_submit", {"text": "4242 4242 4242 4242"})

    assert decision.refused is True
    assert decision.confirmation is None
    assert decision.needs_confirmation is False
    assert decision.step_prompt is False


# -- Confirm rules (06 §6.2) --------------------------------------------------------------


@pytest.mark.parametrize(
    ("tool", "args", "context", "needs_confirmation", "expected"),
    [
        # the server asked (02: confirm_tools or irreversible:true)
        ("desktop.click", CENTRE, {}, True, CONFIRM_SERVER),
        ("desktop.type", {"text": "hello"}, {}, True, CONFIRM_SERVER),
        ("desktop.key", {"keys": "Return"}, {}, True, CONFIRM_SERVER),
        ("desktop.move", CENTRE, {}, True, CONFIRM_SERVER),
        # always for type_submit, whether or not the server asked
        ("desktop.type_submit", {"text": "hello"}, {}, False, CONFIRM_TYPE_SUBMIT),
        ("desktop.type_submit", {"text": "hello"}, {}, True, CONFIRM_TYPE_SUBMIT),
        # a Return after a type in a browser, mail or chat window
        (
            "desktop.key",
            {"keys": "Return"},
            {"typed_this_turn": True, "active_window": FIREFOX},
            False,
            CONFIRM_RETURN_AFTER_TYPE,
        ),
        (
            "desktop.key",
            {"keys": "shift+Return"},
            {"typed_this_turn": True, "active_window": FIREFOX},
            False,
            CONFIRM_RETURN_AFTER_TYPE,
        ),
        # and nothing when one of the three conditions is missing
        ("desktop.key", {"keys": "Return"}, {"typed_this_turn": True, "active_window": KATE}, False, None),
        ("desktop.key", {"keys": "Return"}, {"active_window": FIREFOX}, False, None),
        ("desktop.key", {"keys": "ctrl+l"},
         {"typed_this_turn": True, "active_window": FIREFOX}, False, None),
        # nothing to confirm about a look or a wait
        ("desktop.look", None, {}, False, None),
        ("desktop.wait", {"seconds": 1}, {}, False, None),
    ],
)
def test_the_confirmation_rules(tool, args, context, needs_confirmation, expected):
    decision = decide(tool, args, needs_confirmation=needs_confirmation, **context)

    if expected is None:
        assert_allowed(decision)
    else:
        assert_confirmed(decision, expected)


@pytest.mark.parametrize("window_class", DEFAULT_SUBMIT_WINDOW_CLASSES)
def test_every_browser_mail_and_chat_class_asks_before_a_return(window_class):
    window = WindowInfo(app=window_class, title="a chat")

    decision = decide(
        "desktop.key", {"keys": "Return"}, typed_this_turn=True, active_window=window
    )

    assert_confirmed(decision, CONFIRM_RETURN_AFTER_TYPE)


def test_the_browser_class_match_ignores_case_and_surrounding_space():
    window = WindowInfo(app="  Google-Chrome ", title="a page")

    assert_confirmed(
        decide("desktop.key", {"keys": "Return"}, typed_this_turn=True, active_window=window),
        CONFIRM_RETURN_AFTER_TYPE,
    )


def test_the_submit_window_list_is_configurable():
    gate = SafetyGate(submit_window_classes=("my-chat",))

    decision = gate.decide(
        "desktop.key",
        {"keys": "Return"},
        context=ActionContext(allow_actions=True, typed_this_turn=True, active_window=WindowInfo(app="my-chat")),
    )
    other = gate.decide(
        "desktop.key",
        {"keys": "Return"},
        context=ActionContext(allow_actions=True, typed_this_turn=True, active_window=FIREFOX),
    )

    assert_confirmed(decision, CONFIRM_RETURN_AFTER_TYPE)
    assert_allowed(other)


def test_the_user_can_choose_which_windows_ask_before_a_return():
    gate = SafetyGate(config=Config(confirm_type_classes=("my-chat",), confirm_actions=True))

    asked = gate.decide(
        "desktop.key",
        {"keys": "Return"},
        context=ActionContext(allow_actions=True, typed_this_turn=True, active_window=WindowInfo(app="my-chat")),
    )
    not_asked = gate.decide(
        "desktop.key",
        {"keys": "Return"},
        context=ActionContext(allow_actions=True, typed_this_turn=True, active_window=FIREFOX),
    )

    assert_confirmed(asked, CONFIRM_RETURN_AFTER_TYPE)
    assert_allowed(not_asked)


def test_the_defaults_are_the_config_modules_lists_not_a_second_copy():
    # config.py owns the two lists the settings window shows; the gate must not fork them.
    assert safety.PRIVACY_WINDOW_CLASSES is safety.DEFAULT_PRIVACY_WINDOW_CLASSES
    assert safety.PRIVACY_TITLE_PATTERNS is safety.DEFAULT_PRIVACY_TITLE_PATTERNS
    assert safety.DEFAULT_SUBMIT_WINDOW_CLASSES is safety.DEFAULT_CONFIRM_TYPE_CLASSES


def test_the_submit_window_list_falls_back_to_the_06_defaults():
    assert SafetyGate().submit_window_classes == frozenset(DEFAULT_SUBMIT_WINDOW_CLASSES)
    assert SafetyGate(config=Config()).submit_window_classes == frozenset(
        DEFAULT_SUBMIT_WINDOW_CLASSES
    )


# -- The 15-step question -----------------------------------------------------------------


def test_the_step_question_is_asked_once_after_fifteen_actions():
    fourteen = decide("desktop.click", CENTRE, actions_this_turn=14)
    fifteen = decide("desktop.click", CENTRE, actions_this_turn=15)
    later = decide("desktop.click", CENTRE, actions_this_turn=18)
    already = decide("desktop.click", CENTRE, actions_this_turn=15, step_prompted=True)
    after = decide("desktop.click", CENTRE, actions_this_turn=18, step_prompted=True)

    assert_allowed(fourteen)
    assert fourteen.step_prompt is False
    assert_confirmed(fifteen, "It has taken 15 steps — continue?")
    assert fifteen.step_prompt is True
    assert_confirmed(later, "It has taken 15 steps — continue?")
    assert_allowed(already)
    assert already.step_prompt is False
    assert_allowed(after)


def test_the_step_threshold_is_configurable():
    gate = SafetyGate(step_prompt_after=3)

    decision = gate.decide(
        "desktop.click", CENTRE, context=ActionContext(allow_actions=True, actions_this_turn=3)
    )

    assert_confirmed(decision, "It has taken 3 steps — continue?")
    assert decision.step_prompt is True


def test_a_refused_action_never_raises_the_step_question():
    decision = decide("desktop.click", CENTRE, actions_this_turn=20, cancelled=True)

    assert_refused(decision, REASON_CANCELLED)
    assert decision.step_prompt is False


def test_the_step_question_outranks_the_servers_confirmation_request():
    decision = decide(
        "desktop.click", CENTRE, needs_confirmation=True, actions_this_turn=STEP_PROMPT_AFTER
    )

    assert decision.confirmation == "It has taken 15 steps — continue?"
    assert decision.step_prompt is True


def test_type_submit_outranks_the_servers_confirmation_request():
    decision = decide("desktop.type_submit", {"text": "hello"}, needs_confirmation=True)

    assert_confirmed(decision, CONFIRM_TYPE_SUBMIT)


# -- Protocol integration -----------------------------------------------------------------


def test_decide_request_accepts_the_protocols_action_request():
    request = ActionRequest(
        id="4d0e0d2c-3f6b-4f8b-9a7e-2c2f0f0e0d0d",
        re="turn-1",
        tool="desktop.click",
        args={"x": 640, "y": 360},
        needs_confirmation=True,
    )

    decision = SafetyGate().decide_request(request, context=ActionContext(allow_actions=True))

    assert_confirmed(decision, CONFIRM_SERVER)


def test_decide_request_accepts_anything_with_the_three_fields():
    request = SimpleNamespace(tool="desktop.key", args={"keys": "meta+l"}, needs_confirmation=False)

    decision = SafetyGate().decide_request(request, context=ActionContext(allow_actions=True))

    assert_refused(decision, REASON_KEY_REFUSED)


def test_decide_request_refuses_a_request_without_a_tool():
    decision = SafetyGate().decide_request(SimpleNamespace(), context=ActionContext(allow_actions=True))

    assert_refused(decision, REASON_UNKNOWN_TOOL)


# -- Purity and defaults ------------------------------------------------------------------


def test_the_gate_module_is_a_decision_layer_with_no_qt_and_no_platform_calls():
    source = Path(safety.__file__).read_text(encoding="utf-8")
    imports = [
        line for line in source.splitlines() if line.startswith(("import ", "from "))
    ]

    assert imports  # the test itself would be vacuous otherwise
    for line in imports:
        for forbidden in ("PySide6", "kde_wayland", "fake", "portal", "asyncio", "time", "random"):
            assert forbidden not in line, line


def test_every_reason_is_a_fixed_sentence_with_nothing_from_the_request_in_it():
    reasons = {
        value
        for name, value in vars(safety).items()
        if name.startswith("REASON_") and isinstance(value, str)
    }

    assert len(reasons) >= 15
    for reason in reasons:
        assert reason[0].isalpha()
        assert reason[0].isupper() or reason[0].islower()
        assert "{" not in reason  # never a format string: nothing can be substituted in
        assert not re.search(r"\d{4}", reason)  # no id, code or coordinate on screen


def test_the_default_content_rectangle_is_the_whole_frame():
    # With no letterbox information the gate checks the frame itself, so the corners of a 16:9
    # screen are still clickable and one pixel past them is not.
    assert (FRAME_WIDTH, FRAME_HEIGHT) == (1280, 720)
    assert_allowed(decide("desktop.click", {"x": 0, "y": 0}))
    assert_allowed(decide("desktop.click", {"x": 1279, "y": 719}))
    assert_refused(decide("desktop.click", {"x": 1280, "y": 719}), REASON_OUTSIDE_CONTENT)


def test_a_nonsensical_step_threshold_is_rejected():
    with pytest.raises(ValueError):
        SafetyGate(step_prompt_after=0)


# -- Desktop Bee's own window never receives the bee's keys (live finding, 16 Dec 2026) -----


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("desktop.type", {"text": "Hello from Desktop Bee"}),
        ("desktop.type_submit", {"text": "hello"}),
        ("desktop.key", {"keys": "ctrl+s"}),
    ],
)
@pytest.mark.parametrize(
    "window",
    [
        WindowInfo(app="org.biflok.DesktopBee", title="anything"),
        WindowInfo(app="python3", title="Desktop Bee — overlay"),
    ],
)
def test_keys_and_text_are_refused_while_desktop_bee_has_focus(tool, args, window):
    decision = SafetyGate().decide(
        tool, args, context=ActionContext(allow_actions=True, active_window=window)
    )
    assert decision.ok is False
    assert decision.reason == safety.REASON_OWN_WINDOW


def test_a_click_is_still_allowed_while_desktop_bee_has_focus():
    decision = SafetyGate().decide(
        "desktop.click",
        CENTRE,
        context=ActionContext(
            allow_actions=True, active_window=WindowInfo(app="org.biflok.DesktopBee", title="x")
        ),
    )
    assert decision.reason != safety.REASON_OWN_WINDOW


def test_keys_reach_other_windows():
    decision = SafetyGate().decide(
        "desktop.key",
        {"keys": "ctrl+s"},
        context=ActionContext(allow_actions=True, active_window=WindowInfo(app="org.kde.kate", title="t — Kate")),
    )
    assert decision.ok is True


@pytest.mark.parametrize(
    ("tool", "args", "context"),
    [
        ("desktop.type_submit", {"text": "cat pictures"}, {}),
        ("desktop.key", {"keys": "Return"},
         {"typed_this_turn": True, "active_window": WindowInfo(app="org.kde.konsole")}),
        ("desktop.click", {"x": 100, "y": 100}, {"actions_this_turn": 99}),
    ],
)
def test_with_confirm_actions_off_driving_is_the_permission(tool, args, context):
    gate = SafetyGate(config=Config(confirm_actions=False))
    decision = gate.decide(
        tool, args, needs_confirmation=True,
        context=ActionContext(allow_actions=True, **context),
    )
    assert decision.ok and not decision.needs_confirmation


def test_with_confirm_actions_off_refusals_still_hold():
    gate = SafetyGate(config=Config(confirm_actions=False))
    secret = gate.decide(
        "desktop.type", {"text": "rtn_" + "a" * 40},
        context=ActionContext(allow_actions=True),
    )
    off = gate.decide("desktop.click", {"x": 10, "y": 10}, context=ActionContext())
    assert not secret.ok and not off.ok


def test_the_config_default_is_not_to_ask_and_a_bare_gate_still_asks():
    assert Config().confirm_actions is False
    assert SafetyGate(config=Config()).confirm_actions is False
    assert SafetyGate().confirm_actions is True
