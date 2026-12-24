"""The new-mail watch: reading a mailbox since the last run, and speaking of it once.

C9 of the personal-assistant plan. A run of a mail watch is told the day it last looked and
the newest uid it has already reported, reads the person's own mailbox through the two read
tools of C6, and leaves that uid behind for the next firing. Nothing here reaches a mail
server: the mailbox is a fixture, and the model is scripted over a mock transport.
"""

import json
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import httpx

from biflok import agent_runs, mail, watch_runs
from biflok.config import Backend, Settings
from biflok.tools.policy import Approvals
from biflok.watch_templates import NEW_MAIL, instruction_for, pick
from biflok.watches import Watch

NOW = datetime(2026, 1, 1, 9, 0, tzinfo=timezone.utc)
BANK = {"uid": 101, "date": "Thu, 1 Jan 2026 08:55:00 +0100",
        "from": "Bank <post@bank.test>", "subject": "Your statement is ready", "unread": True}
EMAIL = "Tell me when a new email arrives from the bank"
INSTRUCTION = pick(EMAIL).instruction.format(
    who="the bank", topic="statements", since="the last run")
PERSON = f"mail-watch-fixture-{uuid4().hex[:6]}"


def report(status: str, facts: dict, *, notify: bool = True, outcome: str = "ok") -> dict:
    """One run's answer, digested the way the worker reads it."""
    answer = agent_runs.digest(json.dumps({
        "status": status, "key_facts": facts, "notify": notify, "message": status,
    }))
    return {**answer, "outcome": agent_runs.run_outcome(outcome, answer), "trace_id": None}


def answer_of(uid: int | None, status: str, *, notify: bool = True, **facts) -> dict:
    """An answer that names the newest message it found, as a mail run is asked to."""
    found = {"from": "Bank <post@bank.test>", "subject": "Your statement is ready", **facts}
    if uid is not None:
        found["last_uid"] = uid
    return report(status, found, notify=notify)


def watch(**overrides) -> Watch:
    return Watch.model_validate({
        "id": 1, "person_key": "fixture-owner", "title": "New mail from the bank",
        "instruction": INSTRUCTION, "tools": ["mail.search", "mail.read"],
        "condition": "change", "state": {}, "created_at": NOW, "updated_at": NOW, **overrides,
    })


def after(subject: Watch, decision: watch_runs.Decision) -> Watch:
    """The watch as it stands after a run, so the next run compares with what it stored."""
    return subject.model_copy(update={"state": decision.state})


class FakeMailbox:
    """Stand in for mail.MailClient: the two reads a mail run makes, and nothing else.

    A mailbox hands its uids out in order and never reuses one, which is what makes the uid
    the fact worth keeping: message 101 is the same message whatever the model calls it.
    """

    def __init__(self, *messages: dict) -> None:
        self.messages = {message["uid"]: dict(message) for message in messages}
        self.searches: list[dict] = []

    async def search(self, *, sender=None, subject=None, since=None, unread=False, limit=20):
        self.searches.append({"sender": sender, "subject": subject, "since": since,
                              "unread": unread, "limit": limit})
        newest = sorted(self.messages.values(), key=lambda row: row["uid"], reverse=True)
        return newest[:limit]

    async def search_page(self, *, sender=None, subject=None, since=None, unread=False, limit=20,
                          offset=0, after_uid=None, **_):
        messages = await self.search(sender=sender, subject=subject, since=since, unread=unread,
                                     limit=offset + limit)
        return {"total": len(self.messages), "messages": messages[offset:]}

    async def read(self, uid: int) -> dict:
        return {**self.messages[uid], "text": "Your statement is ready to read.",
                "truncated": False}


def mailbox_opener(mailbox: FakeMailbox):
    """Stand in for mail.mail_for: a mailbox with no account row and no server behind it."""
    def mail_for(engine, box, person_key):
        async def open_mailbox():
            return mailbox
        return open_mailbox
    return mail_for


class PersonRow:
    """Answer the one person lookup a headless run makes; anything else has nowhere to go."""

    def __init__(self, kind: str = "adult") -> None:
        self.kind = kind

    def connect(self):
        return self

    def begin(self):
        raise RuntimeError("The fixture has no database")

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    async def scalar(self, *_args, **_kwargs):
        return None

    async def execute(self, *_args, **_kwargs):
        return self

    def mappings(self):
        return self

    def first(self):
        return {"kind": self.kind, "rules": None}

    def one(self):
        raise RuntimeError("The fixture keeps no configuration revision")


def settings(rounds: int = 2) -> Settings:
    return Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"),
                    tool_rounds=rounds)


def tool_call(name: str, arguments: dict) -> dict:
    return {"choices": [{"message": {"content": None, "tool_calls": [{
        "id": "call-1", "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }]}, "finish_reason": "tool_calls"}]}


def text_reply(text: str) -> dict:
    return {"choices": [{"message": {"content": text}, "finish_reason": "stop"}]}


class ScriptedModel:
    """Search the mailbox once, then answer in the shape a standing task asks for."""

    def __init__(self, answer: str) -> None:
        self.answer = answer
        self.requests: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append(body)
        if any(message.get("role") == "tool" for message in body["messages"]):
            return httpx.Response(200, json=text_reply(self.answer))
        return httpx.Response(200, json=tool_call("mail.search", {}))

    @property
    def told(self) -> str:
        """The instruction the run was given, before the answer rule it appends."""
        return self.requests[0]["messages"][1]["content"].removesuffix(agent_runs.ANSWER_RULE)

    @property
    def tool_results(self) -> list[dict]:
        return [json.loads(message["content"]) for message in self.requests[-1]["messages"]
                if message.get("role") == "tool"]


class FakeStore:
    """Keep the runs a watch makes without a database, the way the table would."""

    def __init__(self) -> None:
        self.runs: list[dict] = []
        self.finished: list[dict] = []

    async def record_run(self, watch_id: int, **values):
        self.runs.append({"watch_id": watch_id, **values})
        return SimpleNamespace(id=len(self.runs), watch_id=watch_id, **values)

    async def complete(self, watch_id: int, **values):
        self.finished.append({"watch_id": watch_id, **values})
        return SimpleNamespace(id=watch_id)


class InstructionTests(unittest.TestCase):
    def test_the_scaffold_names_the_sender_the_subject_and_the_last_run(self):
        template = pick(EMAIL)
        self.assertEqual(template.key, NEW_MAIL)
        self.assertIn("mail.search", template.tools)
        self.assertIn("since {since}", template.instruction)
        self.assertIn("last_uid", template.extraction)

    def test_a_first_run_reads_the_mailbox_from_the_top(self):
        self.assertEqual(instruction_for(watch()), INSTRUCTION)

    def test_a_later_run_is_told_the_day_it_last_looked_and_the_newest_uid(self):
        told = instruction_for(watch(last_run_at=NOW - timedelta(hours=1),
                                    state={"last_uid": 100}))
        self.assertIn(INSTRUCTION, told)
        self.assertIn("since 2026-01-01", told)
        self.assertIn("newer than UID 100", told)
        self.assertIn("Report only the new matching messages", told)

    def test_each_of_the_two_moments_stands_on_its_own(self):
        window = " Look at mail {}. Report only the new matching messages."
        dated = instruction_for(watch(last_run_at=NOW - timedelta(days=2)))
        self.assertEqual(dated, INSTRUCTION + window.format("since 2025-12-30"))
        numbered = instruction_for(watch(state={"last_uid": 100}))
        self.assertEqual(numbered, INSTRUCTION + window.format("newer than UID 100"))

    def test_a_watch_that_reads_no_mail_is_given_exactly_its_own_words(self):
        subject = watch(tools=["web_search", "web.fetch"], instruction="Watch the Qwen4 page",
                        last_run_at=NOW, state={"last_uid": 100})
        self.assertEqual(instruction_for(subject), "Watch the Qwen4 page")


class MailRunTests(unittest.IsolatedAsyncioTestCase):
    async def run_mail(self, mailbox: FakeMailbox, model: ScriptedModel, subject: Watch) -> dict:
        """Run one standing task over a fake mailbox, with the real mail tools bound."""
        state = SimpleNamespace(
            client=httpx.AsyncClient(transport=httpx.MockTransport(model),
                                     base_url="http://fixture.test"),
            settings=settings(), approvals=Approvals(b"fixture-key"), configured_tools=[],
            db=PersonRow(), bridge=None,
        )
        self.addAsyncCleanup(state.client.aclose)
        with patch.object(mail, "mail_for", mailbox_opener(mailbox)):
            return await agent_runs.run_instruction(
                state, PERSON, instruction_for(subject), subject.tools,
            )

    async def test_legacy_or_changed_mailbox_rebases_without_using_the_old_cursor(self):
        state = SimpleNamespace(db=PersonRow(), settings=settings())
        account = mail.MailAccount("imap.example.test", 993, True, "reader", "INBOX", "fixture")
        with (
            patch.object(mail, "account_for", return_value=account),
            patch.object(mail.MailClient, "cursor", return_value=mail.MailboxCursor("replacement", 5)),
            patch.object(agent_runs, "runtime_for") as runtime,
        ):
            for previous_scope in ("", "original"):
                with self.subTest(previous_scope=previous_scope):
                    result = await agent_runs.run_instruction(
                        state, PERSON, INSTRUCTION, watch().tools,
                        mail_after_uid=100, mail_watch_scope=previous_scope,
                    )
                    decision = watch_runs.decide(watch(state={
                        "last_uid": 100, "facts": {"private": "old"}, "facts_hash": "old",
                        "notified_hash": "prior", "budget": 3, "mail_scope": previous_scope,
                    }), result)
                    self.assertFalse(decision.notify)
                    self.assertEqual(decision.state["last_uid"], 5)
                    self.assertEqual(decision.state["mail_scope"], "replacement")
                    self.assertEqual(decision.state["budget"], 3)
                    self.assertNotIn("facts", decision.state)
                    follow_up = watch_runs.decide(
                        watch(state=decision.state), {**answer_of(6, "New message"), "mail_scope": "replacement"},
                    )
                    self.assertTrue(follow_up.notify)
                    self.assertEqual(follow_up.state["last_uid"], 6)
            runtime.assert_not_called()

    async def test_missing_uid_metadata_keeps_the_existing_cursor(self):
        state = SimpleNamespace(db=PersonRow(), settings=settings())
        account = mail.MailAccount("imap.example.test", 993, True, "reader", "INBOX", "fixture")
        with (
            patch.object(mail, "account_for", return_value=account),
            patch.object(mail.MailClient, "cursor", side_effect=LookupError(mail.MAILBOX_CURSOR_UNAVAILABLE)),
        ):
            result = await agent_runs.run_instruction(
                state, PERSON, INSTRUCTION, watch().tools, mail_after_uid=120, mail_watch_scope="original",
            )
        previous = {"last_uid": 120, "mail_scope": "original"}
        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(watch_runs.decide(watch(state=previous), result).state, previous)

    async def test_a_run_finds_the_new_message_and_keeps_its_uid(self):
        mailbox = FakeMailbox(BANK)
        model = ScriptedModel(json.dumps({
            "status": "One new message from the bank about your statement.",
            "key_facts": {"last_uid": 101, "from": BANK["from"], "subject": BANK["subject"]},
            "notify": True, "message": "The bank sent you a statement.",
        }))
        subject = watch(last_run_at=NOW - timedelta(hours=1),
                        state={"facts_hash": "the day before", "facts": {"last_uid": 100},
                               "last_uid": 100})

        answer = await self.run_mail(mailbox, model, subject)

        self.assertEqual(answer["outcome"], "success")
        self.assertEqual(len(mailbox.searches), 1)
        self.assertIn("since 2026-01-01", model.told)
        self.assertIn("newer than UID 100", model.told)
        reported = model.tool_results[0]["data"]["messages"]
        self.assertEqual([message["uid"] for message in reported], [101])
        self.assertEqual(reported[0]["subject"], "Your statement is ready")

        decision = watch_runs.decide(subject, answer)
        self.assertTrue(decision.notify)
        self.assertTrue(decision.changed)
        self.assertEqual(decision.state["last_uid"], 101)
        self.assertEqual(decision.state["facts"]["from"], BANK["from"])

    async def test_a_run_that_finds_nothing_new_keeps_the_uid_it_had(self):
        mailbox = FakeMailbox()
        model = ScriptedModel(json.dumps({
            "status": "No new mail from the bank.",
            "key_facts": {"last_uid": 100, "count": 0},
            "notify": False, "message": "",
        }))
        subject = watch(last_run_at=NOW - timedelta(minutes=15),
                        state={"facts_hash": "the run before", "facts": {"last_uid": 100},
                               "last_uid": 100})

        answer = await self.run_mail(mailbox, model, subject)
        decision = watch_runs.decide(subject, answer)

        self.assertFalse(decision.notify)
        self.assertFalse(decision.changed)
        self.assertEqual(decision.state["last_uid"], 100)

    async def test_the_same_message_is_never_announced_twice(self):
        subject = watch(state={"facts_hash": "the run before", "facts": {"last_uid": 100}})
        first = watch_runs.decide(subject, answer_of(101, "One new message from the bank."))
        self.assertTrue(first.notify)
        self.assertEqual(first.state["last_uid"], 101)

        # The model describes the same message in other words the next time it reads it.
        again = watch_runs.decide(
            after(subject, first),
            answer_of(101, "The same message from the bank is still the newest.",
                      subject="Your statement is ready to read"),
        )
        self.assertFalse(again.notify)
        self.assertFalse(again.changed)
        self.assertEqual(again.reason, "already told")
        self.assertEqual(again.state["last_uid"], 101)

    async def test_a_mail_run_without_a_uid_still_leans_on_the_day(self):
        subject = watch(state={"facts_hash": "the run before", "facts": {"count": 0}})
        decision = watch_runs.decide(subject, answer_of(None, "One new message from the bank."))
        self.assertTrue(decision.notify)
        self.assertNotIn("last_uid", decision.state)

    async def test_a_uid_written_as_a_string_is_read_as_one(self):
        subject = watch(state={"facts_hash": "the run before"})
        decision = watch_runs.decide(subject, answer_of(None, "New mail.", last_uid="101"))
        self.assertEqual(decision.state["last_uid"], 101)

    async def test_the_newest_uid_of_the_mailbox_is_the_one_kept(self):
        subject = watch(state={"facts_hash": "the run before", "last_uid": 300})
        decision = watch_runs.decide(subject, answer_of(250, "An older message turned up."))
        self.assertEqual(decision.state["last_uid"], 300)


class RunnerTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_runner_hands_the_window_to_the_run_and_keeps_the_uid(self):
        seen: list[dict] = []

        async def run(state, person_key, instruction, tool_ids, budget=None, *, mail_after_uid=None):
            seen.append({"person_key": person_key, "instruction": instruction,
                         "tools": list(tool_ids), "budget": budget, "mail_after_uid": mail_after_uid})
            return answer_of(101, "One new message from the bank.", notify=False)

        store = FakeStore()
        subject = watch(last_run_at=NOW - timedelta(hours=1),
                        state={"facts_hash": "the run before", "last_uid": 100})
        with patch.object(watch_runs, "run_instruction", run):
            kept = await watch_runs.run_watch(SimpleNamespace(db=None), subject, store=store)

        self.assertIsNotNone(kept)
        told = seen[0]
        self.assertEqual(told["person_key"], "fixture-owner")
        self.assertEqual(told["tools"], ["mail.search", "mail.read"])
        self.assertIn(INSTRUCTION, told["instruction"])
        self.assertIn("since 2026-01-01", told["instruction"])
        self.assertIn("newer than UID 100", told["instruction"])
        self.assertEqual(told["mail_after_uid"], 100)
        recorded = store.runs[0]
        self.assertEqual(recorded["watch_id"], subject.id)
        self.assertEqual(recorded["state"]["last_uid"], 101)
        self.assertEqual(recorded["outcome"], "success")


if __name__ == "__main__":
    unittest.main()
