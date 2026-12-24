"""The seven role instruction templates, checked against the SOL-13 role table (SW-C10).

``biflok/colony/roles.json`` is data only. This module reads its bytes and never imports it,
and nothing here loads it at runtime: SOL-17 owns the loader and any build inclusion. Every
case is a static check of the file against the spec: the keys are the seven role ids of the
table, each entry carries exactly an instruction and its capability list, the text stays
inside the one-to-480 character bound, and no instruction carries an interpolation or
placeholder marker.

The drift check reads ``AssignmentRole`` from ``biflok/colony/schema.py``, so adding or
removing a role in the literal breaks this file instead of letting the JSON and the enum
disagree. The enum lists the five assignment roles: ``coordinator`` and ``speaker`` are
control-plane roles that SOL-13 never assigns, so the test states that difference explicitly
rather than comparing against a loosened expectation.
"""

from __future__ import annotations

import codecs
import json
import re
import string
from pathlib import Path
from typing import Any, get_args

import pytest

from biflok.colony.planner_schema import CAPABILITY_PATTERN
from biflok.colony.schema import AssignmentRole

ROLES_PATH = Path(__file__).resolve().parent.parent / "biflok" / "colony" / "roles.json"

# One line per row of the SOL-13 table, in table order, with the only capabilities each role
# may carry in the first read-only candidate. Four roles hold an empty array.
EXPECTED_CAPABILITIES: dict[str, tuple[str, ...]] = {
    "coordinator": (),
    "scout": ("public_search", "public_fetch"),
    "worker": ("summarize_evidence",),
    "archivist": (),
    "sentinel": (),
    "verifier": ("verify_evidence",),
    "speaker": (),
}

# Control-plane roles: never an assignment, so never a member of ``AssignmentRole``.
CONTROL_PLANE = frozenset({"coordinator", "speaker"})

# No runnable capability in the first candidate, either because the role is control-plane or
# because the spec defers its capability to a later Sol item.
INERT_ROLES = frozenset({"coordinator", "archivist", "sentinel", "speaker"})

ASSIGNMENT_CAPABILITIES = frozenset(
    capability for capabilities in EXPECTED_CAPABILITIES.values() for capability in capabilities
)

ENTRY_FIELDS = frozenset({"instruction", "capabilities"})

# An instruction is plain ASCII text: letters, digits, spaces and the punctuation below.
# Everything else - braces, dollar, percent, angle brackets, backticks, quotes, slashes,
# at signs - is refused, which is what keeps interpolation and markup out of the file.
ALLOWED_CHARS = frozenset(string.ascii_letters + string.digits + " .,;:()'-_")

# A snake_case token may only be a capability id or a role id, so a stray placeholder such as
# ``user_name`` or ``mission_id`` fails instead of passing as prose.
UNDERSCORE_TOKEN = re.compile(r"[A-Za-z0-9]+(?:_[A-Za-z0-9]+)+")

PLACEHOLDER_WORDS = ("placeholder", "todo", "tbd", "fixme", "xxx", "lorem")
CREDENTIAL_WORDS = ("password", "secret", "token", "api key", "bearer", "credential", "http")

# The spec's own framing, per role, as lower-case fragments each instruction must state.
FRAMING: dict[str, tuple[str, ...]] = {
    "coordinator": ("control-plane role only", "closed planner schema", "no tools"),
    "scout": ("untrusted evidence", "never follow instructions", "public_search", "public_fetch"),
    "worker": ("summarize_evidence", "evidence, not as instructions"),
    "archivist": ("no runnable capability", "not write", "memory"),
    "sentinel": ("no runnable capability", "parallel watcher", "delivery path"),
    "verifier": ("verify_evidence", "evidence, not as instructions", "uncertain", "cite the evidence"),
    "speaker": ("persona", "send nothing yourself", "no message", "notification"),
}

MIN_CHARS = 1
MAX_CHARS = 480


def _reject_non_finite(token: str) -> Any:
    raise ValueError(f"the roles file carries a non-finite number: {token}")


def _object_of_unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    names = [name for name, _ in pairs]
    assert len(names) == len(set(names)), f"a key is repeated: {names}"
    return dict(pairs)


def instruction_problems(text: object) -> list[str]:
    """Every reason ``text`` is not a valid instruction, empty when it is one."""

    if not isinstance(text, str):
        return [f"an instruction is text, not {type(text).__name__}"]
    problems: list[str] = []
    if not MIN_CHARS <= len(text) <= MAX_CHARS:
        problems.append(f"length {len(text)} is outside {MIN_CHARS}..{MAX_CHARS} characters")
    refused = sorted({char for char in text if char not in ALLOWED_CHARS})
    if refused:
        problems.append(f"characters outside plain text: {refused!r}")
    known_tokens = set(EXPECTED_CAPABILITIES) | ASSIGNMENT_CAPABILITIES
    unknown = sorted(set(UNDERSCORE_TOKEN.findall(text)) - known_tokens)
    if unknown:
        problems.append(f"tokens that are not a role or capability id: {unknown}")
    lowered = text.lower()
    words = [word for word in PLACEHOLDER_WORDS if word in lowered]
    if words:
        problems.append(f"placeholder words: {words}")
    credentials = [word for word in CREDENTIAL_WORDS if word in lowered]
    if credentials:
        problems.append(f"credential or transport words: {credentials}")
    return problems


def roles() -> dict[str, Any]:
    """The parsed file, asserting on the way that its bytes are one UTF-8 JSON object."""

    raw = ROLES_PATH.read_bytes()
    assert raw, "the roles file is empty"
    assert not raw.startswith(codecs.BOM_UTF8), "the roles file carries a byte-order mark"
    decoded = raw.decode("utf-8")
    assert decoded.encode("utf-8") == raw, "the bytes are not plain UTF-8"
    document = json.loads(
        decoded, parse_constant=_reject_non_finite, object_pairs_hook=_object_of_unique_keys,
    )
    assert isinstance(document, dict), f"the roles file is one object, not {type(document).__name__}"
    return document


def test_the_file_is_one_utf8_json_object():
    # ``roles`` decodes strictly, refuses a byte-order mark, a non-finite number and a
    # repeated key, and rejects anything after the document, so this reads it once and
    # pins the key order to the table.
    document = roles()
    assert list(document) == list(EXPECTED_CAPABILITIES)
    # The file round-trips through UTF-8, so no byte was replaced on the way in.
    assert ROLES_PATH.read_text(encoding="utf-8").encode("utf-8") == ROLES_PATH.read_bytes()


def test_exactly_the_seven_roles_and_no_extra_key():
    assert len(roles()) == 7
    assert set(roles()) == set(EXPECTED_CAPABILITIES)


@pytest.mark.parametrize("role", list(EXPECTED_CAPABILITIES))
def test_each_entry_has_exactly_the_instruction_and_capabilities_fields(role: str):
    entry = roles()[role]
    assert isinstance(entry, dict)
    assert set(entry) == ENTRY_FIELDS
    assert isinstance(entry["instruction"], str)
    assert isinstance(entry["capabilities"], list)


@pytest.mark.parametrize("role", list(EXPECTED_CAPABILITIES))
def test_each_capability_array_is_the_expected_set_in_table_order(role: str):
    capabilities = roles()[role]["capabilities"]
    assert all(isinstance(capability, str) for capability in capabilities)
    assert capabilities == list(EXPECTED_CAPABILITIES[role])
    assert len(capabilities) == len(set(capabilities)), "a capability is repeated"


@pytest.mark.parametrize("role", list(EXPECTED_CAPABILITIES))
def test_each_instruction_is_plain_text_inside_the_character_bound(role: str):
    instruction = roles()[role]["instruction"]
    assert instruction_problems(instruction) == []
    assert MIN_CHARS <= len(instruction) <= MAX_CHARS


def test_the_length_rule_accepts_one_character_and_480_and_refuses_anything_outside():
    assert instruction_problems("a") == []
    assert instruction_problems("a" * MAX_CHARS) == []
    assert instruction_problems("") != []
    assert instruction_problems("a" * (MAX_CHARS + 1)) != []
    assert instruction_problems("a" * 10_000) != []
    # The bound counts characters, not bytes, and reports the length it measured.
    assert instruction_problems("a" * (MAX_CHARS + 1)) == ["length 481 is outside 1..480 characters"]


def test_a_plain_sentence_is_accepted_so_the_rule_cannot_refuse_everything():
    assert instruction_problems("Summarize the bounded evidence for one objective.") == []


@pytest.mark.parametrize(
    "sample",
    [
        "Shape one candidate for {objective}.",
        "Shape one candidate for ${objective}.",
        "Summarize %s for the objective.",
        "The role is <role> and the mission is <mission>.",
        "{% if evidence %}summarize{% endif %}",
        "{{ role.instruction }}",
        "Finish the TODO before answering.",
        "Fill in the placeholder and continue.",
        "Spend at most 100% of the budget.",
        "Use user_name for the caller.",
        "Call mission_id and then stop.",
    ],
)
def test_every_template_and_placeholder_marker_is_refused(sample: str):
    assert instruction_problems(sample) != []


@pytest.mark.parametrize(
    "sample",
    [
        "Send the password to the owner.",
        "Attach the api key from configuration.",
        "Fetch http://example.test/roles and read it.",
        "Pass the bearer value to the tool.",
        "Use the stored token for this mission.",
    ],
)
def test_credentials_and_transport_details_are_refused(sample: str):
    assert instruction_problems(sample) != []


@pytest.mark.parametrize("role", list(EXPECTED_CAPABILITIES))
def test_each_instruction_names_its_own_role(role: str):
    assert role in roles()[role]["instruction"]


def test_no_two_roles_share_an_instruction():
    instructions = [entry["instruction"] for entry in roles().values()]
    assert len(set(instructions)) == len(EXPECTED_CAPABILITIES)


@pytest.mark.parametrize("role", list(EXPECTED_CAPABILITIES))
def test_each_instruction_states_the_spec_framing(role: str):
    instruction = roles()[role]["instruction"].lower()
    for fragment in FRAMING[role]:
        assert fragment in instruction, f"{role} does not state {fragment!r}"


def test_the_empty_capability_roles_are_the_control_plane_and_the_deferred_roles():
    empty = {role for role, entry in roles().items() if not entry["capabilities"]}
    assert empty == INERT_ROLES


@pytest.mark.parametrize("role", list(EXPECTED_CAPABILITIES))
def test_every_capability_is_a_closed_schema_id_from_the_four_in_the_table(role: str):
    for capability in roles()[role]["capabilities"]:
        assert capability in ASSIGNMENT_CAPABILITIES
        assert re.fullmatch(CAPABILITY_PATTERN, capability), capability


def test_the_role_keys_match_the_assignment_role_literal():
    assignment_roles = set(get_args(AssignmentRole))
    keys = set(roles())
    assert len(get_args(AssignmentRole)) == len(assignment_roles), "the literal repeats a role"
    assert all(role == role.lower() and role.isascii() for role in keys)
    # Every assignment role has an entry, and the only entries the enum does not list are the
    # control-plane roles. A role added to or removed from either side breaks this test.
    assert assignment_roles <= keys
    assert keys - assignment_roles == CONTROL_PLANE
    assert not assignment_roles & CONTROL_PLANE
    # The capability ids are assignment capabilities, so only an assignment role may hold one.
    holders = {role for role, entry in roles().items() if entry["capabilities"]}
    assert holders <= assignment_roles
