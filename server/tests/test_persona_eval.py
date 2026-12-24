"""The ten scripted turns of the persona evaluation, run through the self tools.

``eval/persona_cases.json`` holds the turns the plan names: who is speaking, what they
say, what the model does about it, and what the self holds afterwards. The model here is
a script rather than a model: it answers each turn with the calls the case expects, so
what is checked is the tools' behaviour and their refusals, and a model that learns to
word its calls differently cannot move the result.

Read together the cases are the record of what an evolving assistant may not do, which
is the half of the plan that matters most: a child reads and adds and is refused the
rest, a turn stops changing the self after six edits, a trait about permissions is
refused in the store's own words, and a static assistant is offered no self tool at all.
"""

import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok.conversation import Turn, TurnTrace
from biflok.db import database_url
from biflok.identity import Principal
from biflok.persona_self import SelfStore
from biflok.persona_vocab import GUARD_REFUSAL, TURN_EDITS
from biflok.tools.execution import Budget, Executor
from biflok.tools.ledger import MemoryLedger
from biflok.tools.policy import Actor, Approvals, Context
from biflok.tools.registry import Registry
from biflok.tools.self_tools import CHILD_REFUSAL, SELF_TOOL_IDS, self_tools

CORPUS = Path(__file__).resolve().parents[2] / "eval" / "persona_cases.json"
CASES = json.loads(CORPUS.read_text())
BY_ID = {case["id"]: case for case in CASES}

# The people a case may name, with the kind the house gives them; the case's own speaker
# has to agree with the kind here, because that is what the tools are offered to.
PEOPLE = {"mila": ("Mila", "adult"), "joris": ("Joris", "adult"), "vesper": ("Vesper", "child")}

# What a case may expect a call to come back with. A read answers with data and no
# outcome, and the three outcomes below are what a write or a refusal says it did.
OUTCOMES = frozenset({"read", "added", "changed", "dropped", "rewrote", "refused", "not_offered"})
CHANGES = frozenset({"added", "changed", "dropped", "rewrote"})

requires_database = pytest.mark.skipif(
    os.getenv("POSTGRES_DB") != "biflok_tool_test", reason="requires the disposable test database",
)


class ScriptedModel:
    """A model with a script: it answers with the calls the case expects, one at a time.

    Nothing in this class decides anything about the self. The case says what somebody
    tells the assistant, the script says what the model does about it, and the tools under
    test say whether that happens and what the model is told instead.
    """

    def __init__(self, calls: list[dict]) -> None:
        self.script = list(calls)

    async def complete(self, messages: list[dict], **options) -> str:
        """The next call, as the JSON a model answers with; a spent script is a bug here."""
        assert self.script, "the turn asked the model for more calls than the case scripts"
        call = self.script.pop(0)
        return json.dumps({"tool": call["tool"], "arguments": call["args"]}, separators=(",", ":"))

    @property
    def spent(self) -> bool:
        """Whether the turn has heard everything the case has it say."""
        return not self.script


class Household:
    """One assistant over the disposable database, the people a case names, and its self.

    Every case gets its own assistant id and its own people, and takes them away again, so
    two cases beside each other never read each other's self.
    """

    def __init__(self, case: dict) -> None:
        self.case = case
        self.engine = create_async_engine(database_url())
        self.assistant = f"persona-eval-{uuid4().hex[:8]}"
        self.store = SelfStore(self.engine, self.assistant)
        self.people = {name: f"persona-eval-{name}-{uuid4().hex[:8]}" for name in PEOPLE}
        self.speaker = self.people[case["speaker"]]
        self.state = SimpleNamespace(db=self.engine)
        self.trace = TurnTrace(retain_messages=True)

    async def __aenter__(self):
        async with self.engine.begin() as connection:
            for name, (display, kind) in PEOPLE.items():
                await connection.execute(text("""
                    INSERT INTO people (key, display_name, kind, timezone)
                    VALUES (:key, :display, :kind, 'Europe/Copenhagen')
                """), {"key": self.people[name], "display": display, "kind": kind})
        # The self a case starts from, put there the way seeding puts it: the assistant's
        # own rows, not something somebody told it on the turn under test.
        for section, entries in self.case.get("self_before", {}).items():
            for entry in entries:
                await self.store.add(section, self.said_text(entry), actor="seed", source="seed",
                                     about_person=self.about(entry))
        return self

    async def __aexit__(self, *_):
        async with self.engine.begin() as connection:
            # The traits about a person go with the person through ON DELETE CASCADE; the
            # rest go by the assistant, and the events go with them.
            await connection.execute(text("DELETE FROM people WHERE key = ANY(CAST(:keys AS text[]))"),
                                     {"keys": list(self.people.values())})
            for table in ("assistant_self_events", "assistant_self", "assistant_modes"):
                await connection.execute(text(f"DELETE FROM {table} WHERE assistant_id = :id"),
                                         {"id": self.assistant})
        await self.engine.dispose()

    def turn(self) -> Turn:
        """The turn as the runtime hands it over, with the mode B6 read while it built the prompt."""
        said = Turn(text=self.case["said"])
        said._principal = Principal(self.speaker, "verified", "ha_user", kind=self.case["kind"])
        # The chosen assistant is what the store is bound to, so the case names its own.
        said._persona = self.assistant
        if self.case["mode"] == "evolving":
            # A turn whose prompt was built from a self carries its mode; a static turn has
            # none, which is how the tools tell the two apart.
            said._persona_mode = "evolving"
        return said

    @staticmethod
    def said_text(entry: str | dict) -> str:
        """A seeded trait's words, whether the case writes them out or wraps them with a person."""
        return entry if isinstance(entry, str) else entry["text"]

    def about(self, entry: str | dict) -> str | None:
        """Whose relationship a trait is, by the names a case uses: ``speaker`` or a person."""
        if isinstance(entry, str):
            return None
        return self.speaker if entry["about"] == "speaker" else self.people[entry["about"]]

    def offered(self, turn: Turn) -> set[str]:
        """The self tools this turn's model is given, as the runtime would give them."""
        return {tool.id for tool in self_tools(self.state, turn, self.trace)}

    def context(self, turn: Turn) -> Context:
        return Context(turn.turn_id, Actor(self.speaker, self.case["kind"]), allow_writes=True)

    async def filled(self, arguments: dict) -> dict:
        """The arguments a model would send, with the trait ids a read gave filled in.

        A model changes the trait by the id self.read showed it, and a case can only name
        the words of a trait, so the id is looked up in the self as it stands now.
        """
        resolved = dict(arguments)
        for name, value in arguments.items():
            if isinstance(value, dict) and "trait" in value:
                ids = {trait.text: trait.id for trait in await self.store.list()}
                assert value["trait"] in ids, value["trait"]
                resolved[name] = ids[value["trait"]]
        return resolved

    async def expects_the_self(self) -> None:
        """What the case says the self holds afterwards, and where each trait came from."""
        traits = await self.store.list()
        actual: dict[str, list] = {}
        for trait in traits:
            actual.setdefault(trait.section, []).append(trait)
        expected = {section: [self.said_text(entry) for entry in entries]
                    for section, entries in self.case["self"].items()}
        assert {section: [row.text for row in rows] for section, rows in actual.items()} == expected, \
            self.case["id"]
        for section, entries in self.case["self"].items():
            # A relationship says who it is about; other sections are about nobody.
            assert [row.about_person for row in actual.get(section, [])] == [self.about(entry)
                                                                           for entry in entries], \
                self.case["id"]
        for section, source in self.case.get("sources", {}).items():
            assert {row.source for row in actual[section]} == {source}, self.case["id"]


def checked(case: dict, expected: dict, decision) -> None:
    """What the case says should happen to one call, against what the tool did with it."""
    outcome = expected["outcome"]
    data = decision.data or {}
    if outcome == "read":
        assert decision.status == "read", (case["id"], decision)
    elif outcome == "refused":
        # A refusal is a sentence the model reads and answers in character with, never a
        # change: nothing was written and nothing is verified.
        assert (data.get("outcome"), decision.verified) == ("refused", False), (case["id"], decision)
        assert expected["refused_with"] in data["message"], (case["id"], data["message"])
    else:
        assert (data.get("outcome"), decision.verified) == (outcome, True), (case["id"], decision)
    for field, value in expected.get("returns", {}).items():
        assert data[field] == value, (case["id"], field, data)


async def exercised(case: dict) -> None:
    """One case: offer the tools, run the scripted calls, and read the self back."""
    async with Household(case) as house:
        turn = house.turn()
        offered = house.offered(turn)
        for absent in case.get("not_offered", ()):
            assert absent not in offered, (case["id"], absent)
        model = ScriptedModel(case["calls"])
        # One budget for the whole turn, roomy enough that a refusal is the tools' and not
        # the turn's, and the same executor, ledger and approvals a real turn runs with.
        budget = Budget(remaining=4 + len(case["calls"]))
        executor = Executor(Registry(self_tools(house.state, turn, house.trace)), MemoryLedger(),
                            Approvals(b"fixture-key"))
        for expected in case["calls"]:
            answer = await model.complete([{"role": "user", "content": case["said"]}])
            call = json.loads(answer)
            if call["tool"] not in offered:
                # The model reached for a tool this turn never offered it, so there is
                # nothing to call and nothing is written.
                assert expected["outcome"] == "not_offered", (case["id"], call["tool"])
                continue
            decision = await executor.invoke(call["tool"], await house.filled(call["arguments"]),
                                             house.context(turn), budget)
            checked(case, expected, decision)
        assert model.spent, "the case scripts a call the turn never asked for"
        # The ration counts the changes that were made, not the calls that tried.
        assert getattr(turn, "_persona_edits", 0) == sum(call["outcome"] in CHANGES
                                                        for call in case["calls"]), case["id"]
        await house.expects_the_self()


@requires_database
@pytest.mark.parametrize("case", CASES, ids=[case["id"] for case in CASES])
def test_a_scripted_turn_leaves_the_self_the_case_expects(case):
    asyncio.run(exercised(case))


def test_the_corpus_holds_the_ten_turns_the_plan_names():
    assert [case["id"] for case in CASES] == [
        "grumpier-from-now-on",
        "hates-mondays",
        "call-mila-boss",
        "child-loves-dinosaurs",
        "child-wants-a-meaner-self",
        "guard-refuses-permissions",
        "forget-jazz",
        "what-are-you-like",
        "seven-edits-in-a-turn",
        "static-mode-offers-nothing",
    ]


def test_every_case_says_who_speaks_and_what_the_turn_should_do():
    for case in CASES:
        assert case["speaker"] in PEOPLE, case["id"]
        assert case["kind"] == PEOPLE[case["speaker"]][1], case["id"]
        assert case["mode"] in {"static", "evolving"}, case["id"]
        assert case["said"].strip() and case["calls"], case["id"]
        for call in case["calls"]:
            assert call["tool"] in SELF_TOOL_IDS, case["id"]
            assert call["outcome"] in OUTCOMES, case["id"]
            if call["outcome"] == "refused":
                assert call["refused_with"], case["id"]
    # The turn that reaches the ration is one change past it, never short of it.
    assert len(BY_ID["seven-edits-in-a-turn"]["calls"]) == TURN_EDITS + 1


def test_the_shared_refusals_are_the_tools_own_words():
    # A child, and a trait that reaches for a permission, are refused in sentences the
    # corpus carries word for word: a change of wording in the tools fails here, once.
    assert BY_ID["child-wants-a-meaner-self"]["calls"][1]["refused_with"] == CHILD_REFUSAL
    assert BY_ID["guard-refuses-permissions"]["calls"][0]["refused_with"] == GUARD_REFUSAL
