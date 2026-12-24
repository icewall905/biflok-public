"""Note-taker tests (HB-17, 04 §4.7): fake model and client, MockTransport for the real one.

No network, model endpoint or database is involved. Failure paths assert no user, reply
or note content reaches the logs, only role or exception class names.
"""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
import json
import unittest
from typing import Any

import httpx

from biflok import model_settings
from biflok.config import Backend, Settings
from biflok.health import notes
from biflok.health.client import HealthHubClient
from biflok.health.prompt import HEALTH_NOTE_TAKER
from fixtures.fake_healthhub import FakeHealthHub

BASE = "https://health.example"
TOKEN = "healthhub-fixture-token"
USER_TEXT = "I put the leftover curry in the fridge"
REPLY_TEXT = "Saved the curry for tomorrow."
NOTE_TEXT = "- Open: confirm the leftover curry is today's lunch"


def exchange(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "sent_at": "2026-12-21T11:30:00+00:00",
        "user_text": USER_TEXT,
        "photo_note": None,
        "reply_text": REPLY_TEXT,
        "writes": ["log_food 2026-12-21 lunch #4812"],
    }
    base.update(overrides)
    return base


class FakeModel:
    def __init__(self, reply: Any = NOTE_TEXT, error: BaseException | None = None) -> None:
        self.reply = reply
        self.error = error
        self.calls: list[tuple[str, list[dict[str, Any]]]] = []

    async def __call__(self, role: str, messages: list[dict[str, Any]]) -> str:
        self.calls.append((role, messages))
        if self.error is not None:
            raise self.error
        return self.reply


class FakeClient:
    def __init__(self, response: Any = None, error: BaseException | None = None) -> None:
        self.response = {"stale": False} if response is None else response
        self.error = error
        self.calls: list[dict[str, Any]] = []

    async def put_chat_note(
        self, *, summary: str, through_turn_id: int, person: str | None = None,
        idempotency_key: str | None = None,
    ) -> Any:
        self.calls.append({"summary": summary, "through_turn_id": through_turn_id,
                           "person": person, "idempotency_key": idempotency_key})
        if self.error is not None:
            raise self.error
        return self.response


class TakeNote(unittest.IsolatedAsyncioTestCase):
    async def test_note_saved_with_turn_id_and_primary_prompt(self):
        client, model = FakeClient(), FakeModel()
        result = await notes.take_note(
            exchange(), turn_id=42, client=client, call_model=model, person="ada",
            idempotency_key="note-42", now="2026-12-21T12:00:00+00:00",
        )
        assert result == notes.NoteResult(
            note=NOTE_TEXT, saved=True, stale=False, turn_id=42, error=None,
        )
        assert client.calls == [{
            "summary": NOTE_TEXT, "through_turn_id": 42, "person": "ada",
            "idempotency_key": "note-42",
        }]
        assert len(model.calls) == 1 and model.calls[0][0] == model_settings.PRIMARY_ROLE
        system, user = model.calls[0][1]
        assert system == {"role": "system", "content": HEALTH_NOTE_TAKER}
        assert system["content"] == notes.DEFAULT_PROMPT
        assert notes.PROMPT_KEY == "health.note_taker"
        assert "Write the updated note." in user["content"]

    async def test_custom_prompt_overrides_the_default(self):
        client, model = FakeClient(), FakeModel()
        await notes.take_note(exchange(), turn_id=1, client=client, call_model=model,
                              prompt="CUSTOM NOTE PROMPT")
        assert model.calls[0][1][0] == {"role": "system", "content": "CUSTOM NOTE PROMPT"}

    async def test_invalid_output_is_not_saved(self):
        for raw in ("", "   ", "ok", "x", "- hi"):
            client, model = FakeClient(), FakeModel(reply=raw)
            result = await notes.take_note(exchange(), turn_id=4, client=client,
                                           call_model=model)
            assert result.note is None and result.saved is False
            assert result.turn_id == 4 and result.error == "invalid_output"
            assert client.calls == []

    async def test_model_failure_does_not_raise_or_log_content(self):
        client = FakeClient()
        model = FakeModel(error=RuntimeError("upstream secret-detail"))
        with self.assertLogs("biflok.health.notes", "WARNING") as logs:
            result = await notes.take_note(
                exchange(user_text="USER-PRIVATE-TEXT", reply_text="REPLY-PRIVATE-TEXT"),
                turn_id=7, client=client, call_model=model,
            )
        assert result == notes.NoteResult(
            note=None, saved=False, stale=False, turn_id=7, error="RuntimeError",
        )
        assert client.calls == []
        logged = "\n".join(logs.output)
        assert "RuntimeError" in logged and model_settings.PRIMARY_ROLE in logged
        for forbidden in ("USER-PRIVATE-TEXT", "REPLY-PRIVATE-TEXT",
                          "upstream secret-detail", USER_TEXT, REPLY_TEXT):
            assert forbidden not in logged

    async def test_invalid_turn_id_skips_model_and_client(self):
        for bad in (None, "7", 7.0, True):
            client, model = FakeClient(), FakeModel()
            result = await notes.take_note(exchange(), turn_id=bad, client=client,
                                           call_model=model)
            assert result == notes.NoteResult(
                note=None, saved=False, stale=False, turn_id=None, error="invalid_turn_id",
            )
            assert client.calls == [] and model.calls == []

    async def test_save_failure_does_not_raise_or_log_content(self):
        client = FakeClient(error=RuntimeError(f"failed saving {NOTE_TEXT}"))
        with self.assertLogs("biflok.health.notes", "WARNING") as logs:
            result = await notes.take_note(exchange(), turn_id=9, client=client,
                                           call_model=FakeModel())
        assert result.saved is False and result.stale is False
        assert result.turn_id == 9 and result.note == NOTE_TEXT
        assert result.error == "RuntimeError"
        logged = "\n".join(logs.output)
        assert "RuntimeError" in logged
        assert NOTE_TEXT not in logged and "failed saving" not in logged
        assert USER_TEXT not in logged and REPLY_TEXT not in logged

    async def test_save_failure_without_prior_parse_keeps_error_class_only(self):
        client = FakeClient(error=ValueError("bad"))
        result = await notes.take_note(exchange(), turn_id=2, client=client,
                                       call_model=FakeModel())
        assert result.error == "ValueError" and result.saved is False

    async def test_secret_looking_note_is_rejected_without_saving(self):
        client = FakeClient()
        model = FakeModel(reply="- account password: hunter2abc")
        result = await notes.take_note(exchange(), turn_id=3, client=client,
                                       call_model=model)
        assert result.note is None and result.saved is False
        assert result.turn_id == 3 and result.error == "secret_rejected"
        assert client.calls == []

    async def test_stale_response_is_not_saved(self):
        client = FakeClient(response={"stale": True})
        result = await notes.take_note(exchange(), turn_id=5, client=client,
                                       call_model=FakeModel())
        assert result == notes.NoteResult(
            note=NOTE_TEXT, saved=False, stale=True, turn_id=5, error=None,
        )
        assert client.calls[0]["through_turn_id"] == 5

    async def test_non_mapping_success_response_is_treated_as_saved(self):
        client = FakeClient(response=None)
        result = await notes.take_note(exchange(), turn_id=6, client=client,
                                       call_model=FakeModel())
        assert result.saved is True and result.stale is False


class ParseNote(unittest.TestCase):
    def test_exact_120_words_is_kept(self):
        words = [f"w{i}" for i in range(120)]
        text = " ".join(words)
        assert notes.parse_note(text) == text
        assert len(notes.parse_note(text).split()) == 120

    def test_121_words_trims_to_first_120_on_the_single_line_fallback(self):
        words = [f"w{i}" for i in range(121)]
        parsed = notes.parse_note(" ".join(words))
        assert parsed == " ".join(words[:120])
        assert len(parsed.split()) == 120
        assert "w120" not in parsed

    def test_huge_single_line_takes_first_120_whole_words(self):
        words = ["alpha-beta"] * 200
        parsed = notes.parse_note("- " + " ".join(words))
        assert len(parsed.split()) == 120 and parsed == "- " + " ".join(words[:119])

    def test_multiline_keeps_whole_lines_under_the_limit(self):
        line1 = "- " + " ".join(f"a{i}" for i in range(58))  # 59 words
        line2 = "- " + " ".join(f"b{i}" for i in range(59))  # 60 words -> 119
        line3 = "- late"
        assert notes.parse_note(f"{line1}\n{line2}\n{line3}") == f"{line1}\n{line2}"
        straddling = "- " + " ".join(f"c{i}" for i in range(61))  # 62 words
        assert notes.parse_note(f"{line1}\n{straddling}") == line1

    def test_think_control_tokens_and_code_fences_are_stripped(self):
        raw = (
            "<think>planning the note\n- dropped\n\n</think><|channel|>\n"
            "- Open: ask about lunch\n```text\n- Second line\n```\n<|end|>"
        )
        assert notes.parse_note(raw) == "- Open: ask about lunch\n- Second line"

    def test_empty_or_too_short_returns_none(self):
        for raw in ("", "   ", "ok", "- hi", "🤔", None, 42):
            assert notes.parse_note(raw) is None

    def test_output_never_exceeds_120_words(self):
        for raw in (" ".join(["w"] * 300), "\n".join(["- " + " ".join(["w"] * 60)] * 3)):
            parsed = notes.parse_note(raw)
            assert parsed is not None and len(parsed.split()) <= 120


class PrepareMessages(unittest.TestCase):
    def test_timezone_previous_note_prior_turns_and_current_exchange(self):
        prior = [
            {"at": "2026-09-21T05:30:00+00:00", "user_text": "Old note",
             "photo_note": "toast", "reply_text": "Got it",
             "writes": ["log_food 2026-09-21 breakfast #1", "save_memory x"]},
            {"sent_at": "not-a-date", "user_text": "Bad ts", "photo_note": None,
             "reply_text": "Okay", "writes": None},
            SimpleNamespace(user_text="No ts", reply_text="Fine", photo_note="",
                            writes="a\nb"),
        ]
        current = {"at": "2026-09-21T12:00:00Z", "user_text": "Now", "photo_note": None,
                   "reply_text": "Yes", "writes": ["log_food 2026-09-21 lunch #2"]}
        messages = notes.prepare_messages(
            current, prior_turns=prior,
            previous_note={"summary": "- old thread", "as_of": "2026-09-20T10:00:00+00:00"},
            person_name="Ada", now="2026-09-21T10:00:00+00:00",
            timezone="Europe/Copenhagen",
        )
        assert messages[0] == {"role": "system", "content": HEALTH_NOTE_TAKER}
        assert messages[1]["role"] == "user"
        text = messages[1]["content"]
        assert text.startswith(
            "Current time: Mon 21/09 12:00 (Europe/Copenhagen)\n\nPREVIOUS NOTE:\n"
            "- old thread\n(as of 2026-09-20T10:00:00+00:00)\n\n"
            "EXCHANGES, oldest first (the last one just happened):\n\n"
        )
        assert text.endswith("Write the updated note.")
        assert ("[Mon 21/09 07:30] Ada said: Old note [toast]\n"
                "  Hale replied: Got it\n"
                "  Written to the database: log_food 2026-09-21 breakfast #1 | save_memory x") in text
        assert ("[not-a-date] Ada said: Bad ts\n"
                "  Hale replied: Okay\n"
                "  Written to the database: NOTHING") in text
        assert ("[unknown] Ada said: No ts\n"
                "  Hale replied: Fine\n"
                "  Written to the database: a | b") in text
        assert ("[Mon 21/09 14:00] Ada said: Now\n"
                "  Hale replied: Yes\n"
                "  Written to the database: log_food 2026-09-21 lunch #2") in text
        order = ["Old note", "Bad ts", "No ts", "said: Now"]
        assert [text.index(marker) for marker in order] == sorted(
            text.index(marker) for marker in order
        )

    def test_previous_note_variants_and_default_name(self):
        base = notes.prepare_messages(
            exchange(sent_at="2026-09-21T08:00:00+00:00"), previous_note=None,
            now=datetime(2026, 9, 21, 10, 0),
        )
        user = base[1]["content"]
        assert "PREVIOUS NOTE:\nnone yet" in user
        assert "[Mon 21/09 10:00] the person said:" in user
        assert "Current time: Mon 21/09 10:00 (Europe/Copenhagen)" in user
        assert "PREVIOUS NOTE:\nnone yet" in notes.prepare_messages(
            exchange(), previous_note="   ", now="2026-09-21T10:00:00Z",
        )[1]["content"]
        assert "PREVIOUS NOTE:\nnone yet" in notes.prepare_messages(
            exchange(), previous_note={"summary": "", "as_of": "Mon 21/09"},
            now="2026-09-21T10:00:00Z",
        )[1]["content"]
        plain = notes.prepare_messages(
            exchange(), previous_note="- keep this", now="2026-09-21T10:00:00Z",
        )[1]["content"]
        assert "PREVIOUS NOTE:\n- keep this\n\nEXCHANGES" in plain
        mapping = notes.prepare_messages(
            exchange(), previous_note={"summary": "- keep this", "as_of": None},
            now="2026-09-21T10:00:00Z",
        )[1]["content"]
        assert "PREVIOUS NOTE:\n- keep this\n\nEXCHANGES" in mapping

    def test_naive_utc_conversion_and_invalid_timezone_fallback(self):
        turn = exchange(sent_at="2026-12-21T11:30:00+00:00")
        user = notes.prepare_messages(turn, now="2026-12-21T12:00:00+00:00",
                                      timezone="Europe/Copenhagen")[1]["content"]
        assert "[Mon 21/12 12:30]" in user
        user_utc = notes.prepare_messages(turn, now="2026-12-21T12:00:00+00:00",
                                          timezone="Not/AZone")[1]["content"]
        assert "[Mon 21/12 11:30]" in user_utc


class ModelCall(unittest.IsolatedAsyncioTestCase):
    async def test_model_call_uses_primary_role_thinking_off_and_max_tokens(self):
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200, json={
                "choices": [{"message": {"content": NOTE_TEXT}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 50, "completion_tokens": 12},
            })

        settings = Settings(
            api_key="fixture",
            primary=Backend(url="http://primary.test/v1", model="primary-model"),
            fallback=Backend(url="http://fallback.test/v1", model="fallback-model"),
        )
        saved = model_settings.ModelSettings(
            role_endpoints={"primary": "primary", "fallback": "fallback"},
        )
        messages = notes.prepare_messages(exchange(), now="2026-12-21T12:00:00Z")
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler),
                                     trust_env=False) as client:
            call = notes.model_call(client, settings, saved)
            assert await call(model_settings.PRIMARY_ROLE, messages) == NOTE_TEXT
        assert len(seen) == 1
        body = json.loads(seen[0].content)
        assert seen[0].url.host == "primary.test"
        assert body["model"] == "primary-model"
        assert body["max_tokens"] == notes.DEFAULT_MAX_TOKENS == 512
        assert body["chat_template_kwargs"] == {"enable_thinking": False}
        assert body["messages"] == messages

class RealClientNote(unittest.IsolatedAsyncioTestCase):
    async def test_real_client_puts_chat_note_body_and_handles_stale(self):
        fake = FakeHealthHub()
        transport = httpx.MockTransport(fake.handler)
        async with HealthHubClient(BASE, TOKEN, transport=transport) as client:
            first = await notes.take_note(
                exchange(), turn_id=5, client=client, call_model=FakeModel(NOTE_TEXT),
                person="ada", idempotency_key="note-5", now="2026-12-21T12:00:00Z",
            )
            assert first.note == NOTE_TEXT and first.saved is True
            assert first.stale is False and first.turn_id == 5 and first.error is None
            assert [(call["method"], call["path"]) for call in fake.calls] == [
                ("PUT", "/chat/note"),
            ]
            assert fake.calls[0]["body"] == {"summary": NOTE_TEXT, "through_turn_id": 5}
            assert fake.calls[0]["query"] == {"person": "ada"}
            assert fake.calls[0]["idempotency_key"] == "note-5"

            stale = await notes.take_note(
                exchange(), turn_id=5, client=client,
                call_model=FakeModel("- replacement note"), person="ada",
                now="2026-12-21T12:00:00Z",
            )
            assert stale.note == "- replacement note"
            assert stale.saved is False and stale.stale is True
            assert stale.turn_id == 5 and stale.error is None
            assert fake.calls[1]["body"] == {
                "summary": "- replacement note", "through_turn_id": 5,
            }

            newer = await notes.take_note(
                exchange(), turn_id=8, client=client,
                call_model=FakeModel("- newer note"), person="ada",
                now="2026-12-21T12:00:00Z",
            )
            assert newer.saved is True and newer.stale is False
            assert fake.calls[2]["body"] == {
                "summary": "- newer note", "through_turn_id": 8,
            }
            assert fake.note["through_turn_id"] == 8

if __name__ == "__main__":
    unittest.main()
