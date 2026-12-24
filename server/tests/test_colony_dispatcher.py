"""The colony dispatcher contract: one action key, one approval binding, no retry.

``biflok/colony/dispatcher.py`` holds the four pure decisions SOL-15 states before any SQL,
route or adapter call:

* ``action_id`` names the one ledger row a proposal may claim, so a retried request collides
  with the row its first attempt already made instead of making a second.
* ``approval_fingerprint`` binds the short-lived approval proof to one exact session, owner,
  mission, proposal, tool, target and normalized argument object.
* ``claim_eligible`` is the preflight before a durable claim: only ``awaiting_approval`` with
  no ledger row, all three colony flags and an approval that is valid right now.
* ``reconcile_proposal`` projects a canonical ledger outcome onto a proposal, and never turns
  an incomplete effect into a retriable one.

This file is the SOL-15 "Swarm boundary" paragraph. ``IdempotencyTests`` adds a mock adapter
harness built only from the real pure functions, the real ``MemoryLedger`` and a counting fake
adapter: it shows that the claim winner alone reaches the adapter, that a repeat request after
``running``, ``unverified`` or ``uncertain`` sends nothing, and that a returned adapter response
is not success by itself. No network, no database and no provider is touched; every identity in
this file is invented.

Not here, on purpose: atomic link and claim, approval issuance and revalidation, crash windows,
owner and target enforcement, and the SQL of stale-ledger recovery all belong to the SOL-17
runtime integration. Cancellation and retry surfaces wait for SOL-18 and SOL-19, which is where
SW-D08 picks them up.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from hashlib import sha256
from itertools import product
import json
import inspect
from typing import Any, get_args
import unittest
from uuid import UUID

from biflok.colony.dispatcher import (
    action_id,
    approval_fingerprint,
    claim_eligible,
    reconcile_proposal,
)
from biflok.colony.schema import ProposalStatus, compact_json
from biflok.tools.ledger import Action, MemoryLedger, Status, TerminalStatus

# Synthetic identities only. No household, mission, tool or target here ever existed.
MISSION = UUID("11111111-1111-4111-8111-111111111111")
PROPOSAL = UUID("22222222-2222-4222-8222-222222222222")
OTHER_MISSION = UUID("33333333-3333-4333-8333-333333333333")
OTHER_PROPOSAL = UUID("44444444-4444-4444-8444-444444444444")
TURN = UUID("55555555-5555-4555-8555-555555555555")

SESSION = "fixture-session-alpha"
OWNER = "fixture-owner-alpha"
OTHER_OWNER = "fixture-owner-beta"
TOOL = "fixture.observe"
TARGET = "fixture-target-office"
ARGUMENTS: dict[str, Any] = {
    "entity": "fixture.sensor.demo",
    "scope": {"beta": 2, "alpha": 1},
    "select": ["first", "second"],
}

ACTION_PREFIX = "colony-action-v1"
APPROVAL_PREFIX = "colony-approval-v1"

# The payload the spec writes down, byte for byte, for MISSION and PROPOSAL above.
EXPECTED_ACTION_PAYLOAD = (
    b'["colony-action-v1","11111111-1111-4111-8111-111111111111",'
    b'"22222222-2222-4222-8222-222222222222"]'
)

# The axes of the matrices below, in the order their Literals declare them.
PROPOSAL_STATUSES: tuple[ProposalStatus, ...] = (
    "proposed", "awaiting_approval", "denied", "applied", "uncertain", "failed", "cancelled",
)
LEDGER_STATUSES: tuple[Status | None, ...] = (
    None, "running", "applied", "unverified", "refused", "uncertain",
)
TERMINAL_LEDGER_STATUSES: tuple[TerminalStatus, ...] = (
    "applied", "unverified", "refused", "uncertain",
)
PENDING_PROPOSAL_STATUSES: tuple[ProposalStatus, ...] = ("proposed", "awaiting_approval")
TERMINAL_PROPOSAL_STATUSES: tuple[ProposalStatus, ...] = (
    "applied", "uncertain", "denied", "failed", "cancelled",
)
FLAG_AXES: tuple[str, ...] = ("planning", "execution", "live_actions", "approved_now")

# ``reconcile_proposal``'s table for a pending proposal, written out independently of the
# module it checks.
PENDING_MAPPING: dict[Status | None, ProposalStatus] = {
    None: "awaiting_approval",
    "running": "awaiting_approval",
    "applied": "applied",
    "unverified": "uncertain",
    "refused": "uncertain",
    "uncertain": "uncertain",
}


def canonical(value: Any) -> bytes:
    """Serialize the canonical JSON SOL-15 asks for, without importing the module's helper."""
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")


def action_payload(mission_id: UUID | str, proposal_id: UUID | str) -> list[str]:
    return [ACTION_PREFIX, str(mission_id), str(proposal_id)]


def ident(*, mission_id: Any = MISSION, proposal_id: Any = PROPOSAL) -> str:
    return action_id(mission_id=mission_id, proposal_id=proposal_id)


def ledger_action(action: str) -> Action:
    """The existing ``tool_actions`` row a colony proposal links, with synthetic content."""
    return Action(id=action, turn_id=TURN, actor_id=OWNER, tool=TOOL, target=TARGET)


def fingerprint_fields(**overrides: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "session_id": SESSION,
        "owner_key": OWNER,
        "mission_id": MISSION,
        "proposal_id": PROPOSAL,
        "tool_id": TOOL,
        "target": TARGET,
        "arguments": ARGUMENTS,
    }
    fields.update(overrides)
    return fields


def ledger_with(status: Status | None) -> MemoryLedger:
    """A ledger already holding this action's row in ``status``, claimed as a caller would."""
    ledger = MemoryLedger()
    if status is None:
        return ledger
    action = ident()
    if asyncio.run(ledger.claim(ledger_action(action))) is not None:
        raise AssertionError("the fixture ledger already held this action")
    if status != "running":
        asyncio.run(ledger.finish(action, status))
    return ledger


class DigestAssertions(unittest.TestCase):
    """A colony key is always one SHA-256 hex digest in lower case."""

    def assertDigest(self, value: Any, label: str = "") -> None:
        self.assertIsInstance(value, str, label)
        self.assertEqual(len(value), 64, label)
        self.assertEqual(value, value.lower(), label)
        self.assertRegex(value, r"\A[0-9a-f]{64}\Z", label)


class SpecAxisTests(unittest.TestCase):
    """The matrices below are exhaustive only while these are the declared statuses."""

    def test_the_declared_axes_match_the_spec(self):
        self.assertEqual(get_args(ProposalStatus), PROPOSAL_STATUSES)
        self.assertEqual(get_args(Status), tuple(s for s in LEDGER_STATUSES if s is not None))
        self.assertEqual(get_args(TerminalStatus), TERMINAL_LEDGER_STATUSES)
        self.assertEqual(PROPOSAL_STATUSES[1], "awaiting_approval")
        self.assertEqual(
            set(TERMINAL_PROPOSAL_STATUSES) | set(PENDING_PROPOSAL_STATUSES),
            set(PROPOSAL_STATUSES),
        )
        self.assertEqual(len(FLAG_AXES), 4)


class ActionIdentityTests(DigestAssertions):
    """``action_id``: one key per (mission, proposal), and no other pair shares it."""

    def test_one_proposal_keeps_one_key_across_repeated_calls(self):
        keys = {ident() for _ in range(25)}
        self.assertEqual(len(keys), 1)
        self.assertDigest(keys.pop())
        self.assertDigest(ident(mission_id=OTHER_MISSION, proposal_id=OTHER_PROPOSAL))

    def test_the_key_is_the_digest_of_the_exact_canonical_payload(self):
        self.assertEqual(
            action_id(mission_id=MISSION, proposal_id=PROPOSAL),
            sha256(EXPECTED_ACTION_PAYLOAD).hexdigest(),
        )
        # The same payload, built by the local canonicalizer and by the module's helper.
        self.assertEqual(canonical(action_payload(MISSION, PROPOSAL)), EXPECTED_ACTION_PAYLOAD)
        self.assertEqual(compact_json(action_payload(MISSION, PROPOSAL)), EXPECTED_ACTION_PAYLOAD)

    def test_the_payload_is_the_three_element_array_in_the_spec_order(self):
        payload = json.loads(EXPECTED_ACTION_PAYLOAD)
        self.assertEqual(payload, [ACTION_PREFIX, str(MISSION), str(PROPOSAL)])
        self.assertEqual(payload[0], "colony-action-v1")
        self.assertEqual(payload[1], str(MISSION))
        self.assertEqual(payload[2], str(PROPOSAL))
        # Position, not sorting, orders the key: the same three strings in another order are a
        # different action. The payload holds no JSON object, so no object key order can reach
        # the digest the way it reaches an arguments mapping.
        for member in payload:
            self.assertNotIsInstance(member, dict)
        reordered = sha256(canonical([payload[2], payload[1], payload[0]])).hexdigest()
        self.assertNotEqual(
            reordered, action_id(mission_id=MISSION, proposal_id=PROPOSAL),
        )

    def test_each_id_is_independent_of_the_other(self):
        missions = (MISSION, OTHER_MISSION, UUID("66666666-6666-4666-8666-666666666666"))
        proposals = (PROPOSAL, OTHER_PROPOSAL, UUID("77777777-7777-4777-8777-777777777777"))
        keys = {
            (str(mission), str(proposal)): ident(mission_id=mission, proposal_id=proposal)
            for mission, proposal in product(missions, proposals)
        }
        self.assertEqual(len(set(keys.values())), len(keys))
        base = ident()
        for mission in missions[1:]:
            with self.subTest(changed="mission", value=str(mission)):
                self.assertNotEqual(ident(mission_id=mission), base)
        for proposal in proposals[1:]:
            with self.subTest(changed="proposal", value=str(proposal)):
                self.assertNotEqual(ident(proposal_id=proposal), base)
                self.assertNotEqual(
                    ident(mission_id=MISSION, proposal_id=proposal),
                    ident(mission_id=MISSION, proposal_id=PROPOSAL),
                )

    def test_a_swapped_pair_is_a_different_action(self):
        self.assertNotEqual(
            ident(mission_id=MISSION, proposal_id=OTHER_PROPOSAL),
            ident(mission_id=OTHER_PROPOSAL, proposal_id=MISSION),
        )
        self.assertNotEqual(
            ident(mission_id=OTHER_MISSION, proposal_id=OTHER_PROPOSAL),
            ident(mission_id=OTHER_PROPOSAL, proposal_id=OTHER_MISSION),
        )
        self.assertNotEqual(ident(), ident(mission_id=PROPOSAL, proposal_id=MISSION))

    def test_a_uuid_object_and_its_string_form_agree(self):
        # The parameter is a UUID, and the key is defined over ``str()`` of it: every object
        # that is the same value and every canonical text form of it must give the same key.
        variants: dict[str, tuple[Any, Any]] = {
            "objects": (MISSION, PROPOSAL),
            "str": (str(MISSION), str(PROPOSAL)),
            "fstring": (f"{MISSION}", f"{PROPOSAL}"),
            "reparsed": (UUID(str(MISSION)), UUID(str(PROPOSAL))),
            "from-bytes": (UUID(bytes=MISSION.bytes), UUID(bytes=PROPOSAL.bytes)),
            "from-int": (UUID(int=MISSION.int), UUID(int=PROPOSAL.int)),
            "mixed": (MISSION, str(PROPOSAL)),
        }
        expected = ident()
        for label, (mission, proposal) in variants.items():
            with self.subTest(form=label):
                self.assertEqual(
                    ident(mission_id=mission, proposal_id=proposal), expected, label,
                )

    def test_the_key_takes_the_two_ids_and_nothing_else(self):
        # No clock, worker identity or attempt number is an input: repeated calls give one key.
        parameters = inspect.signature(action_id).parameters
        self.assertEqual(set(parameters), {"mission_id", "proposal_id"})
        self.assertTrue(all(p.kind is p.KEYWORD_ONLY for p in parameters.values()))
        first = ident()
        self.assertEqual(len({ident() for _ in range(25)}), 1)
        self.assertEqual(ident(), first)


class ApprovalFingerprintTests(DigestAssertions):
    """``approval_fingerprint``: an approval reaches one action and no other."""

    def test_every_field_is_in_the_canonical_payload(self):
        payload = canonical([
            APPROVAL_PREFIX, SESSION, OWNER, str(MISSION), str(PROPOSAL), TOOL, TARGET, ARGUMENTS,
        ])
        decoded = json.loads(payload)
        self.assertEqual(
            decoded,
            [APPROVAL_PREFIX, SESSION, OWNER, str(MISSION), str(PROPOSAL), TOOL, TARGET,
             {"entity": "fixture.sensor.demo", "scope": {"alpha": 1, "beta": 2},
              "select": ["first", "second"]}],
        )
        self.assertEqual(decoded[0], "colony-approval-v1")
        self.assertEqual(
            approval_fingerprint(**fingerprint_fields()), sha256(payload).hexdigest(),
        )
        self.assertDigest(approval_fingerprint(**fingerprint_fields()))

    def test_the_prefix_is_the_approval_one_and_not_the_action_one(self):
        digest = approval_fingerprint(**fingerprint_fields())
        without_prefix = sha256(canonical([
            SESSION, OWNER, str(MISSION), str(PROPOSAL), TOOL, TARGET, ARGUMENTS,
        ])).hexdigest()
        with_action_prefix = sha256(canonical([
            ACTION_PREFIX, SESSION, OWNER, str(MISSION), str(PROPOSAL), TOOL, TARGET, ARGUMENTS,
        ])).hexdigest()
        self.assertNotEqual(digest, without_prefix)
        self.assertNotEqual(digest, with_action_prefix)

    def test_changing_one_field_at_a_time_changes_the_digest(self):
        changed = {
            "session_id": "fixture-session-beta",
            "owner_key": OTHER_OWNER,
            "mission_id": OTHER_MISSION,
            "proposal_id": OTHER_PROPOSAL,
            "tool_id": "fixture.observe.other",
            "target": "fixture-target-kitchen",
            "arguments": {"entity": "fixture.sensor.demo"},
        }
        self.assertEqual(set(changed), set(fingerprint_fields()))
        digests = {"base": approval_fingerprint(**fingerprint_fields())}
        for name, value in changed.items():
            with self.subTest(field=name):
                digests[name] = approval_fingerprint(**fingerprint_fields(**{name: value}))
                self.assertNotEqual(digests[name], digests["base"], name)
                self.assertDigest(digests[name], name)
        self.assertEqual(len(set(digests.values())), len(digests))

    def test_the_fingerprint_is_stable_across_repeated_calls(self):
        digests = {approval_fingerprint(**fingerprint_fields()) for _ in range(25)}
        self.assertEqual(len(digests), 1)

    def test_object_key_order_does_not_change_the_digest(self):
        base = approval_fingerprint(**fingerprint_fields())
        variants: dict[str, dict[str, Any]] = {
            "shuffled": {
                "select": ["first", "second"],
                "scope": {"beta": 2, "alpha": 1},
                "entity": "fixture.sensor.demo",
            },
            "nested-sorted": {
                "entity": "fixture.sensor.demo",
                "scope": {"alpha": 1, "beta": 2},
                "select": ["first", "second"],
            },
        }
        for label, arguments in variants.items():
            with self.subTest(order=label):
                self.assertEqual(
                    approval_fingerprint(**fingerprint_fields(arguments=arguments)), base, label,
                )
        # Objects inside a list are normalized by key as well, at any depth.
        self.assertEqual(
            approval_fingerprint(**fingerprint_fields(
                arguments={"items": [{"beta": 2, "alpha": 1}, {"gamma": 3}]},
            )),
            approval_fingerprint(**fingerprint_fields(
                arguments={"items": [{"alpha": 1, "beta": 2}, {"gamma": 3}]},
            )),
        )

    def test_list_order_is_significant_and_is_not_normalized(self):
        base = approval_fingerprint(**fingerprint_fields())
        reversed_list = {**ARGUMENTS, "select": ["second", "first"]}
        self.assertNotEqual(
            approval_fingerprint(**fingerprint_fields(arguments=reversed_list)), base,
        )
        # An ordered pair of arguments is not collapsed into an unordered set.
        self.assertNotEqual(
            approval_fingerprint(**fingerprint_fields(arguments={"items": [{"a": 1}, {"b": 2}]})),
            approval_fingerprint(**fingerprint_fields(arguments={"items": [{"b": 2}, {"a": 1}]})),
        )

    def test_two_missions_are_never_conflated(self):
        base = approval_fingerprint(**fingerprint_fields())
        other_mission = approval_fingerprint(**fingerprint_fields(mission_id=OTHER_MISSION))
        other_proposal = approval_fingerprint(**fingerprint_fields(proposal_id=OTHER_PROPOSAL))
        swapped = approval_fingerprint(**fingerprint_fields(
            mission_id=OTHER_PROPOSAL, proposal_id=OTHER_MISSION,
        ))
        self.assertEqual(len({base, other_mission, other_proposal, swapped}), 4)

    def test_two_owners_are_never_conflated(self):
        base = approval_fingerprint(**fingerprint_fields())
        other_owner = approval_fingerprint(**fingerprint_fields(owner_key=OTHER_OWNER))
        other_session = approval_fingerprint(**fingerprint_fields(
            session_id="fixture-session-beta",
        ))
        self.assertEqual(len({base, other_owner, other_session}), 3)
        self.assertNotEqual(
            approval_fingerprint(**fingerprint_fields(owner_key=OWNER, session_id=OTHER_OWNER)),
            approval_fingerprint(**fingerprint_fields(owner_key=OTHER_OWNER, session_id=OWNER)),
        )

    def test_every_digest_is_a_lower_case_sha256_hex(self):
        for owner in (OWNER, OTHER_OWNER):
            with self.subTest(owner=owner):
                self.assertDigest(approval_fingerprint(**fingerprint_fields(owner_key=owner)))


class ClaimEligibilityTests(unittest.TestCase):
    """``claim_eligible``: a preflight that admits exactly one combination and no other."""

    def test_the_full_matrix_admits_one_combination(self):
        admitted: list[tuple[ProposalStatus, Status | None, tuple[bool, ...]]] = []
        checked = 0
        for proposal_status in PROPOSAL_STATUSES:
            for ledger_status in LEDGER_STATUSES:
                for flags in product((False, True), repeat=len(FLAG_AXES)):
                    planning, execution, live_actions, approved_now = flags
                    expected = (
                        proposal_status == "awaiting_approval"
                        and ledger_status is None
                        and planning and execution and live_actions and approved_now
                    )
                    with self.subTest(
                        proposal=proposal_status, ledger=ledger_status,
                        planning=planning, execution=execution,
                        live_actions=live_actions, approved_now=approved_now,
                    ):
                        self.assertIs(
                            claim_eligible(
                                proposal_status=proposal_status,
                                ledger_status=ledger_status,
                                planning=planning,
                                execution=execution,
                                live_actions=live_actions,
                                approved_now=approved_now,
                            ),
                            expected,
                        )
                    checked += 1
                    if expected:
                        admitted.append((proposal_status, ledger_status, flags))
        self.assertEqual(checked, len(PROPOSAL_STATUSES) * len(LEDGER_STATUSES) * 2 ** 4)
        self.assertEqual(checked, 672)
        self.assertEqual(admitted, [("awaiting_approval", None, (True, True, True, True))])

    def test_only_awaiting_approval_may_claim(self):
        for proposal_status in PROPOSAL_STATUSES:
            with self.subTest(proposal=proposal_status):
                self.assertIs(claim_eligible(
                    proposal_status=proposal_status, ledger_status=None,
                    planning=True, execution=True, live_actions=True, approved_now=True,
                ), proposal_status == "awaiting_approval")

    def test_the_only_admitted_combination_needs_an_absent_ledger(self):
        self.assertIn(None, LEDGER_STATUSES)
        for ledger_status in LEDGER_STATUSES[1:]:
            with self.subTest(ledger=ledger_status):
                self.assertIs(claim_eligible(
                    proposal_status="awaiting_approval", ledger_status=ledger_status,
                    planning=True, execution=True, live_actions=True, approved_now=True,
                ), False)
        self.assertIs(claim_eligible(
            proposal_status="awaiting_approval", ledger_status=None,
            planning=True, execution=True, live_actions=True, approved_now=True,
        ), True)

    def test_every_flag_is_required_on_its_own(self):
        for name in FLAG_AXES:
            with self.subTest(flag=name):
                flags = dict.fromkeys(FLAG_AXES, True)
                flags[name] = False
                self.assertIs(claim_eligible(
                    proposal_status="awaiting_approval", ledger_status=None, **flags,
                ), False)
        self.assertIs(claim_eligible(
            proposal_status="awaiting_approval", ledger_status=None,
            planning=True, execution=True, live_actions=True, approved_now=True,
        ), True)

    def test_an_expired_or_revoked_approval_cannot_claim(self):
        # Expiry and revocation are not extra arguments: the trusted caller's re-check reports
        # them as ``approved_now=False``, which is the only form the preflight sees.
        for label in ("expired", "revoked", "stale-session", "policy-refused"):
            with self.subTest(approval=label):
                self.assertIs(claim_eligible(
                    proposal_status="awaiting_approval", ledger_status=None,
                    planning=True, execution=True, live_actions=True, approved_now=False,
                ), False)
        self.assertIs(claim_eligible(
            proposal_status="awaiting_approval", ledger_status=None,
            planning=True, execution=True, live_actions=True, approved_now=True,
        ), True)

    def test_every_existing_ledger_row_blocks_the_preflight(self):
        self.assertEqual(len(TERMINAL_LEDGER_STATUSES), 4)
        for ledger_status in LEDGER_STATUSES[1:]:
            with self.subTest(ledger=ledger_status):
                self.assertIs(claim_eligible(
                    proposal_status="awaiting_approval", ledger_status=ledger_status,
                    planning=True, execution=True, live_actions=True, approved_now=True,
                ), False)


class ReconcileProposalTests(unittest.TestCase):
    """``reconcile_proposal``: every mapping, and no terminal state reconsidered."""

    def test_every_pending_mapping(self):
        for proposal_status in PENDING_PROPOSAL_STATUSES:
            for ledger_status in LEDGER_STATUSES:
                expected = PENDING_MAPPING[ledger_status]
                if proposal_status == "proposed" and expected == "awaiting_approval":
                    expected = "proposed"
                with self.subTest(proposal=proposal_status, ledger=ledger_status):
                    self.assertEqual(
                        reconcile_proposal(proposal_status, ledger_status=ledger_status),
                        expected,
                    )

    def test_absent_and_running_keep_the_current_pending_status(self):
        for proposal_status in PENDING_PROPOSAL_STATUSES:
            for ledger_status in (None, "running"):
                with self.subTest(proposal=proposal_status, ledger=ledger_status):
                    status = reconcile_proposal(proposal_status, ledger_status=ledger_status)
                    self.assertEqual(status, proposal_status)
                    self.assertNotEqual(status, "applied")
                    self.assertNotEqual(status, "uncertain")

    def test_unverified_and_uncertain_both_become_uncertain(self):
        for proposal_status in PENDING_PROPOSAL_STATUSES:
            for ledger_status in ("unverified", "uncertain"):
                with self.subTest(proposal=proposal_status, ledger=ledger_status):
                    self.assertEqual(
                        reconcile_proposal(proposal_status, ledger_status=ledger_status),
                        "uncertain",
                    )

    def test_applied_becomes_applied(self):
        for proposal_status in PENDING_PROPOSAL_STATUSES:
            with self.subTest(proposal=proposal_status):
                self.assertEqual(
                    reconcile_proposal(proposal_status, ledger_status="applied"), "applied",
                )

    def test_terminal_proposal_states_are_immutable(self):
        self.assertEqual(len(TERMINAL_PROPOSAL_STATUSES), 5)
        for proposal_status in TERMINAL_PROPOSAL_STATUSES:
            for ledger_status in LEDGER_STATUSES:
                with self.subTest(proposal=proposal_status, ledger=ledger_status):
                    self.assertEqual(
                        reconcile_proposal(proposal_status, ledger_status=ledger_status),
                        proposal_status,
                    )

    def test_the_projection_never_invents_a_status(self):
        for proposal_status in PROPOSAL_STATUSES:
            for ledger_status in LEDGER_STATUSES:
                with self.subTest(proposal=proposal_status, ledger=ledger_status):
                    self.assertIn(
                        reconcile_proposal(proposal_status, ledger_status=ledger_status),
                        PROPOSAL_STATUSES,
                    )


# --------------------------------------------------------------------------------------------
# The mock adapter harness.
#
# Nothing below is production code, and nothing outside this file imports it. It is a test
# double for the SOL-17 runtime built out of the real pure functions (``claim_eligible``,
# ``action_id``, ``reconcile_proposal``) and the real ``MemoryLedger``. The only fake part is
# the adapter, which counts each invocation so a test can prove how many sends happened.
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class AdapterReply:
    """What a fake adapter returns: an opaque handle, and whether the state was observed.

    A handle on its own is not success. SOL-15 requires adapter confirmation of observed state;
    ``observed=False`` is a provider that accepted the call without that confirmation.
    """

    handle: str
    observed: bool = True


class AdapterTimeout(RuntimeError):
    """A fake adapter that never replied: an indeterminate failure, not a retryable one."""


@dataclass
class CountingAdapter:
    """A fake adapter that records every invocation it receives."""

    reply: AdapterReply | None = None
    fail: bool = False
    entered: asyncio.Event | None = None
    release: asyncio.Event | None = None
    calls: list[tuple[str, str, str, dict[str, Any]]] = field(default_factory=list)

    async def apply(
        self, *, action: str, tool_id: str, target: str, arguments: dict[str, Any],
    ) -> AdapterReply:
        self.calls.append((action, tool_id, target, dict(arguments)))
        if self.entered is not None:
            self.entered.set()
        if self.release is not None:
            await self.release.wait()
        if self.fail:
            raise AdapterTimeout("the fixture adapter never replied")
        return self.reply if self.reply is not None else AdapterReply(handle="fixture-handle-1")

    @property
    def count(self) -> int:
        return len(self.calls)


@dataclass(frozen=True)
class Reported:
    """What the harness reports for one request."""

    proposal_status: ProposalStatus
    sent: bool
    ledger_status: Status | None
    reply: AdapterReply | None = None


class MockRuntime:
    """The SOL-15 claim-then-send path, with a counting fake adapter at its end.

    ``dispatch`` is the whole path: the ``claim_eligible`` preflight, then the claim.
    ``claim_and_send`` is the claim itself, which two callers who both passed the preflight can
    reach at the same time. The ``MemoryLedger`` settles who wins, exactly as the unique durable
    record does in SOL-15: the caller whose ``claim`` returned ``None`` alone reaches the
    adapter, and a caller whose ``claim`` returned a status reconciles and returns.
    """

    def __init__(self, ledger: MemoryLedger, adapter: CountingAdapter) -> None:
        self.ledger = ledger
        self.adapter = adapter

    async def dispatch(
        self,
        *,
        proposal_status: ProposalStatus,
        mission_id: UUID = MISSION,
        proposal_id: UUID = PROPOSAL,
        planning: bool = True,
        execution: bool = True,
        live_actions: bool = True,
        approved_now: bool = True,
    ) -> Reported:
        action = ident(mission_id=mission_id, proposal_id=proposal_id)
        ledger_status = self.ledger.actions.get(action)
        if not claim_eligible(
            proposal_status=proposal_status,
            ledger_status=ledger_status,
            planning=planning,
            execution=execution,
            live_actions=live_actions,
            approved_now=approved_now,
        ):
            return Reported(
                reconcile_proposal(proposal_status, ledger_status=ledger_status),
                False,
                ledger_status,
            )
        return await self.claim_and_send(action=action, proposal_status=proposal_status)

    async def claim_and_send(
        self, *, action: str, proposal_status: ProposalStatus,
    ) -> Reported:
        existing = await self.ledger.claim(ledger_action(action))
        if existing is not None:
            # The claim conflict: reconcile the row that already exists and send nothing.
            return Reported(
                reconcile_proposal(proposal_status, ledger_status=existing), False, existing,
            )
        outcome: TerminalStatus = "uncertain"
        reply: AdapterReply | None = None
        try:
            reply = await self.adapter.apply(
                action=action, tool_id=TOOL, target=TARGET, arguments=ARGUMENTS,
            )
            outcome = "applied" if reply.observed else "unverified"
        except AdapterTimeout:
            outcome = "uncertain"
        await self.ledger.finish(action, outcome)
        return Reported(
            reconcile_proposal(proposal_status, ledger_status=outcome), True, outcome, reply,
        )


def harness(
    ledger: MemoryLedger | None = None, adapter: CountingAdapter | None = None,
) -> tuple[MockRuntime, MemoryLedger, CountingAdapter]:
    held = MemoryLedger() if ledger is None else ledger
    counted = CountingAdapter() if adapter is None else adapter
    return MockRuntime(held, counted), held, counted


class IdempotencyTests(unittest.TestCase):
    """The claim winner alone sends, and no later request sends again."""

    def test_only_the_claim_winner_reaches_the_adapter(self):
        async def scenario() -> tuple[Reported, Reported, MemoryLedger, CountingAdapter]:
            entered, release = asyncio.Event(), asyncio.Event()
            runtime, ledger, adapter = harness(adapter=CountingAdapter(
                entered=entered, release=release, reply=AdapterReply(handle="fixture-handle-1"),
            ))
            action = ident()
            winner = asyncio.create_task(runtime.claim_and_send(
                action=action, proposal_status="awaiting_approval",
            ))
            await entered.wait()  # the winner is inside the adapter, holding a `running` row
            loser = await runtime.claim_and_send(
                action=action, proposal_status="awaiting_approval",
            )
            release.set()
            return await winner, loser, ledger, adapter

        winner, loser, ledger, adapter = asyncio.run(scenario())
        self.assertEqual(adapter.count, 1)
        self.assertEqual(adapter.calls[0][0], ident())
        self.assertEqual(adapter.calls[0][1], TOOL)
        self.assertEqual(adapter.calls[0][2], TARGET)
        self.assertEqual(adapter.calls[0][3], ARGUMENTS)
        self.assertIs(winner.sent, True)
        self.assertIs(loser.sent, False)
        self.assertEqual(loser.ledger_status, "running")
        self.assertEqual(loser.proposal_status, "awaiting_approval")
        self.assertIsNone(loser.reply)
        self.assertEqual(winner.ledger_status, "applied")
        self.assertEqual(winner.proposal_status, "applied")
        self.assertEqual(ledger.actions, {ident(): "applied"})
        self.assertEqual(sum(1 for report in (winner, loser) if report.sent), adapter.count)

    def test_a_repeat_after_the_claim_made_only_one_adapter_call(self):
        async def scenario() -> tuple[list[Reported], MemoryLedger, CountingAdapter]:
            runtime, ledger, adapter = harness()
            reports = [
                await runtime.dispatch(proposal_status="awaiting_approval") for _ in range(3)
            ]
            return reports, ledger, adapter

        reports, ledger, adapter = asyncio.run(scenario())
        self.assertEqual(adapter.count, 1)
        self.assertIs(reports[0].sent, True)
        self.assertEqual([report.sent for report in reports[1:]], [False, False])
        self.assertEqual({report.proposal_status for report in reports}, {"applied"})
        self.assertEqual(ledger.actions, {ident(): "applied"})

    def test_a_repeat_after_a_running_row_sends_nothing(self):
        ledger = ledger_with("running")

        async def scenario() -> tuple[list[Reported], CountingAdapter]:
            runtime, _, adapter = harness(ledger=ledger)
            reports = [
                await runtime.dispatch(proposal_status="awaiting_approval") for _ in range(3)
            ]
            return reports, adapter

        reports, adapter = asyncio.run(scenario())
        self.assertEqual(adapter.count, 0)
        self.assertEqual([report.sent for report in reports], [False, False, False])
        self.assertEqual({report.proposal_status for report in reports}, {"awaiting_approval"})
        self.assertEqual({report.reply for report in reports}, {None})
        self.assertEqual(ledger.actions, {ident(): "running"})

    def test_a_repeat_after_an_unverified_or_uncertain_row_sends_nothing(self):
        for status in ("unverified", "uncertain"):
            with self.subTest(ledger=status):
                ledger = ledger_with(status)

                async def scenario() -> tuple[list[Reported], CountingAdapter]:
                    runtime, _, adapter = harness(ledger=ledger)
                    reports = [
                        await runtime.dispatch(proposal_status="awaiting_approval")
                        for _ in range(3)
                    ]
                    return reports, adapter

                reports, adapter = asyncio.run(scenario())
                self.assertEqual(adapter.count, 0)
                self.assertEqual([report.sent for report in reports], [False, False, False])
                self.assertEqual({report.proposal_status for report in reports}, {"uncertain"})
                self.assertEqual(ledger.actions, {ident(): status})

    def test_a_claimed_attempt_ends_in_a_ledger_terminal_state(self):
        cases: dict[str, tuple[CountingAdapter, Status]] = {
            "confirmed": (
                CountingAdapter(reply=AdapterReply(handle="fixture-handle-1")), "applied",
            ),
            "unconfirmed": (
                CountingAdapter(reply=AdapterReply(handle="fixture-handle-2", observed=False)),
                "unverified",
            ),
            "indeterminate": (CountingAdapter(fail=True), "uncertain"),
        }
        for label, (adapter, expected) in cases.items():
            with self.subTest(outcome=label):
                async def scenario() -> tuple[Reported, MemoryLedger, CountingAdapter]:
                    runtime, ledger, counted = harness(adapter=adapter)
                    return (
                        await runtime.dispatch(proposal_status="awaiting_approval"),
                        ledger,
                        counted,
                    )

                report, ledger, counted = asyncio.run(scenario())
                self.assertIs(report.sent, True)
                self.assertEqual(counted.count, 1)
                self.assertEqual(ledger.actions.get(ident()), expected)
                self.assertIn(ledger.actions[ident()], TERMINAL_LEDGER_STATUSES)
                self.assertNotEqual(ledger.actions[ident()], "running")
                self.assertEqual(report.ledger_status, expected)
                # Once terminal, the row may not be finalized a second time.
                with self.assertRaises(RuntimeError):
                    asyncio.run(ledger.finish(ident(), "applied"))

    def test_a_returned_response_alone_is_not_success(self):
        async def scenario() -> tuple[Reported, MemoryLedger, CountingAdapter]:
            runtime, ledger, adapter = harness(adapter=CountingAdapter(
                reply=AdapterReply(handle="fixture-handle-unverified", observed=False),
            ))
            return (
                await runtime.dispatch(proposal_status="awaiting_approval"), ledger, adapter,
            )

        report, ledger, adapter = asyncio.run(scenario())
        self.assertIsNotNone(report.reply)
        self.assertEqual(
            report.reply.handle, "fixture-handle-unverified",  # type: ignore[union-attr]
        )
        self.assertEqual(adapter.count, 1)
        self.assertEqual(ledger.actions[ident()], "unverified")
        self.assertEqual(report.proposal_status, "uncertain")
        self.assertNotEqual(report.proposal_status, "applied")

    def test_a_running_row_blocks_every_further_send(self):
        ledger = ledger_with("running")

        async def scenario() -> tuple[list[Reported], CountingAdapter]:
            runtime, _, adapter = harness(ledger=ledger)
            reports: list[Reported] = []
            for _ in range(5):
                reports.append(await runtime.dispatch(proposal_status="awaiting_approval"))
                reports.append(await runtime.claim_and_send(
                    action=ident(), proposal_status="awaiting_approval",
                ))
                reports.append(await runtime.dispatch(
                    proposal_status="awaiting_approval",
                    planning=True, execution=True, live_actions=True, approved_now=True,
                ))
            return reports, adapter

        reports, adapter = asyncio.run(scenario())
        self.assertEqual(adapter.count, 0)
        self.assertEqual([report.sent for report in reports], [False] * len(reports))
        self.assertEqual(ledger.actions, {ident(): "running"})
        self.assertEqual({report.ledger_status for report in reports}, {"running"})

    def test_an_indeterminate_attempt_is_never_retried(self):
        async def scenario() -> tuple[list[Reported], MemoryLedger, CountingAdapter]:
            runtime, ledger, adapter = harness(adapter=CountingAdapter(fail=True))
            reports = [await runtime.dispatch(proposal_status="awaiting_approval")]
            reports += [
                await runtime.dispatch(proposal_status="awaiting_approval") for _ in range(3)
            ]
            return reports, ledger, adapter

        reports, ledger, adapter = asyncio.run(scenario())
        self.assertEqual(adapter.count, 1)
        self.assertIs(reports[0].sent, True)
        self.assertEqual(reports[0].ledger_status, "uncertain")
        self.assertIsNone(reports[0].reply)
        self.assertEqual(reports[0].proposal_status, "uncertain")
        self.assertEqual([report.sent for report in reports[1:]], [False, False, False])
        self.assertEqual(ledger.actions, {ident(): "uncertain"})

    def test_recovery_of_a_stale_row_reads_the_outcome_and_sends_nothing(self):
        # ``settle_stale`` moves a stale running row to uncertain; the dispatcher only reads it.
        ledger = ledger_with("running")
        ledger.actions[ident()] = "uncertain"

        async def scenario() -> tuple[Reported, CountingAdapter]:
            runtime, _, adapter = harness(ledger=ledger)
            return await runtime.dispatch(proposal_status="awaiting_approval"), adapter

        report, adapter = asyncio.run(scenario())
        self.assertEqual(adapter.count, 0)
        self.assertIs(report.sent, False)
        self.assertEqual(report.proposal_status, "uncertain")

    def test_the_preflight_admits_a_fresh_request_and_refuses_the_same_one_afterwards(self):
        async def scenario() -> tuple[bool, bool, CountingAdapter]:
            runtime, ledger, adapter = harness()
            before = claim_eligible(
                proposal_status="awaiting_approval", ledger_status=ledger.actions.get(ident()),
                planning=True, execution=True, live_actions=True, approved_now=True,
            )
            await runtime.dispatch(proposal_status="awaiting_approval")
            after = claim_eligible(
                proposal_status="awaiting_approval", ledger_status=ledger.actions.get(ident()),
                planning=True, execution=True, live_actions=True, approved_now=True,
            )
            return before, after, adapter

        before, after, adapter = asyncio.run(scenario())
        self.assertIs(before, True)
        self.assertIs(after, False)
        self.assertEqual(adapter.count, 1)

    def test_two_actions_of_one_mission_are_sent_once_each(self):
        async def scenario() -> tuple[list[Reported], CountingAdapter]:
            runtime, _, adapter = harness()
            reports = []
            for proposal in (PROPOSAL, OTHER_PROPOSAL, PROPOSAL, OTHER_PROPOSAL):
                reports.append(await runtime.dispatch(
                    proposal_status="awaiting_approval", proposal_id=proposal,
                ))
            return reports, adapter

        reports, adapter = asyncio.run(scenario())
        self.assertEqual(adapter.count, 2)
        self.assertEqual(
            [call[0] for call in adapter.calls],
            [ident(), ident(proposal_id=OTHER_PROPOSAL)],
        )
        self.assertEqual([report.sent for report in reports], [True, True, False, False])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
