"""Retirement contract: canonical cookies, assistant IDs, wake aliases and dedup keys.

Fixtures are synthetic. Retired input spellings appear only to prove they no longer configure
cookies, assistant aliases, wake matching or public request values.
"""

from __future__ import annotations

import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from uuid import NAMESPACE_URL, uuid4, uuid5

from pydantic import ValidationError
from starlette.responses import Response

from biflok import arithmetic, assistants, auth, fast_path, matrix_research, me_api, persisted_keys, proactive, routing, soundboard
from biflok.colony import shadow
from biflok.config import Backend, Settings
from biflok.conversation import Turn
from biflok.conversation_settings import ConversationSettings
from biflok.routing.catalog import Catalog
from biflok.routing.engine import RoutingInput, intake

TOKEN = "a" * 43
RETIRED_COOKIE = "retinue_session"
RETIRED_ASSISTANT = "retinue"


class _Result:
    def __init__(self, row):
        self.row = row

    def mappings(self):
        return self

    def one_or_none(self):
        return self.row


class _Connection:
    def __init__(self, engine):
        self.engine = engine

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        return False

    async def execute(self, statement, params=None):
        self.engine.queries.append(params)
        return _Result(self.engine.row)


class _Engine:
    def __init__(self, row=None):
        self.row = row
        self.queries = []

    def connect(self):
        return _Connection(self)

    def begin(self):
        return _Connection(self)


def _settings() -> Settings:
    return Settings(api_key="fixture-key", primary=Backend(url="http://model.fixture/v1", model="fixture"))


def _request(cookies, engine=None):
    return SimpleNamespace(
        cookies=cookies,
        app=SimpleNamespace(state=SimpleNamespace(settings=_settings(), db=engine)),
    )


class RetiredCookieTests(unittest.TestCase):
    def test_login_writes_only_the_canonical_cookie(self):
        response = Response()
        auth.set_session_cookie(_request({}), response, TOKEN)
        headers = response.headers.getlist("set-cookie")
        self.assertTrue(any(header.startswith(f"{auth.COOKIE}={TOKEN};") for header in headers), headers)
        self.assertFalse(any(header.startswith(f"{RETIRED_COOKIE}=") for header in headers), headers)

    def test_only_the_canonical_cookie_reads_a_session(self):
        for name, expected in ((auth.COOKIE, "fixture-admin"), (RETIRED_COOKIE, None)):
            with self.subTest(name=name):
                engine = _Engine({"username": "fixture-admin", "role": "admin", "due": False})
                response = Response()
                if expected is None:
                    with self.assertRaises(Exception):
                        asyncio.run(auth.session_user(_request({name: TOKEN}, engine), response))
                    self.assertEqual(engine.queries, [])
                else:
                    user = asyncio.run(auth.session_user(_request({name: TOKEN}, engine), response))
                    self.assertEqual(user["username"], expected)
                    self.assertEqual(engine.queries, [{"token": auth.digest(TOKEN), "renew": auth.RENEW_SECONDS}])

    def test_logout_deletes_only_the_canonical_cookie(self):
        engine = _Engine()
        response = Response()
        result = asyncio.run(auth.logout(
            _request({auth.COOKIE: TOKEN, RETIRED_COOKIE: "b" * 43}, engine), response,
        ))
        self.assertEqual(result, {"signed_out": True})
        self.assertEqual([query["token"] for query in engine.queries], [auth.digest(TOKEN)])
        headers = "\n".join(response.headers.getlist("set-cookie"))
        self.assertIn(f"{auth.COOKIE}=\"\"", headers)
        self.assertNotIn(f"{RETIRED_COOKIE}=", headers)

    def test_session_token_reads_only_the_canonical_cookie(self):
        self.assertEqual(auth.session_token(SimpleNamespace(cookies={auth.COOKIE: TOKEN})), TOKEN)
        self.assertEqual(auth.session_token(SimpleNamespace(cookies={RETIRED_COOKIE: TOKEN})), "")
        self.assertEqual(auth.session_token(SimpleNamespace(cookies={})), "")


class RetiredAssistantTests(unittest.TestCase):
    def test_only_canonical_and_profile_assistant_ids_validate(self):
        turn = Turn.model_validate({"text": "Hello"})
        self.assertEqual(turn.assistant_id, "biflok")
        self.assertEqual(Turn.model_validate({"text": "Hello", "assistant_id": "biflok"}).assistant_id, "biflok")
        self.assertEqual(Turn.model_validate({"text": "Hello", "assistant_id": "mycroft"}).assistant_id, "mycroft")
        with self.assertRaises(ValidationError):
            Turn.model_validate({"text": "Hello", "assistant_id": RETIRED_ASSISTANT})

    def test_saved_conversation_default_rejects_the_retired_default_id(self):
        self.assertEqual(ConversationSettings().lab_assistant, "biflok")
        self.assertEqual(ConversationSettings.model_validate({"lab_assistant": "mycroft"}).lab_assistant, "mycroft")
        with self.assertRaises(ValidationError):
            ConversationSettings.model_validate({"lab_assistant": RETIRED_ASSISTANT})

    def test_designer_path_parameter_rejects_the_retired_default_id(self):
        from biflok import admin
        from pydantic import TypeAdapter

        adapter = TypeAdapter(admin.SelfAssistant)
        self.assertEqual(adapter.validate_python("biflok"), "biflok")
        self.assertEqual(adapter.validate_python("mycroft"), "mycroft")
        with self.assertRaises(ValidationError):
            adapter.validate_python(RETIRED_ASSISTANT)

    def test_a_saved_retired_preference_falls_back_to_the_default_without_an_alias(self):
        class ScalarConnection(_Connection):
            async def scalar(self, statement, params=None):
                return RETIRED_ASSISTANT

        engine = _Engine()
        engine.connect = lambda: ScalarConnection(engine)
        with patch.object(assistants, "describe", return_value=None):
            self.assertEqual(asyncio.run(assistants.chosen(engine, "fixture-person")), "biflok")

    def test_choosing_writes_the_canonical_default(self):
        engine = _Engine()
        asyncio.run(assistants.choose(engine, "fixture-person", "biflok"))
        self.assertEqual(engine.queries[-1]["value"], json.dumps("biflok"))


class RetiredWakeTests(unittest.TestCase):
    def test_builtin_biflok_wake_works_and_the_retired_default_spelling_does_not(self):
        self.assertEqual(soundboard.find_clip("Hey Biflok, what sound does a duck make?"), "duck")
        self.assertIsNone(soundboard.find_clip("Hey Retinue, what sound does a duck make?"))
        self.assertTrue(fast_path.asked_the_time("Hey Biflok, what time is it?"))
        self.assertFalse(fast_path.asked_the_time("Hey Retinue, what time is it?"))
        self.assertEqual(fast_path.media_command("Hey Biflok, pause"), "pause")
        self.assertEqual(arithmetic.reply("Hey Biflok, what is six plus four? Give just the number."), "10.")
        self.assertIsNone(arithmetic.reply("Hey Retinue, what is six plus four? Give just the number."))

    def test_persona_and_other_builtin_wake_names_still_work(self):
        self.assertTrue(fast_path.asked_the_time("hey Mycroft, what time is it?"))
        self.assertEqual(arithmetic.reply("Hey Mycroft, what is six plus four? Give just the number."), "10.")
        catalog = Catalog()
        for text in ("Hey Biflok, turn on the kitchen light", "Hey Mycroft, turn on the kitchen light"):
            spoken = intake(RoutingInput(text=text), catalog)
            self.assertTrue(spoken.addressed, text)
            self.assertEqual(spoken.text, "turn on the kitchen light")
        self.assertIsNotNone(routing.gate.TRAILING_NAME.search("turn on the kitchen light, biflok"))
        self.assertIsNotNone(routing.gate.TRAILING_NAME.search("turn on the kitchen light, mycroft"))

    def test_user_assistant_name_data_is_preserved_not_rewritten(self):
        from biflok import person_context

        name = "Retinue"  # synthetic existing household preference value
        rendered = person_context.render(
            {"display_name": "Alex"}, [], assistant_name=name, full=True,
        )
        self.assertIn(name, rendered)


class PersistedDedupTests(unittest.TestCase):
    def test_persisted_idempotency_namespaces_are_unchanged_for_retirement(self):
        event_id = "web:fixture-event"
        request_id = uuid4()
        self.assertEqual(shadow.KEY_PREFIX, persisted_keys.COLONY_SHADOW)
        self.assertEqual(shadow._request_key(event_id),
                         uuid5(NAMESPACE_URL, persisted_keys.COLONY_SHADOW + event_id))
        self.assertEqual(matrix_research.event_key(event_id),
                         uuid5(NAMESPACE_URL, persisted_keys.MATRIX_RESEARCH + event_id))
        self.assertEqual(me_api.web_research_event("fixture-person", request_id),
                         "web:" + str(uuid5(
                             NAMESPACE_URL, f"{persisted_keys.WEB_RESEARCH}fixture-person:{request_id}")))
        self.assertEqual(me_api.planner_snooze_key("fixture-person", 7),
                         uuid5(NAMESPACE_URL, f"{persisted_keys.PLANNER_SNOOZE}fixture-person:7"))
        self.assertEqual(proactive.brief_idempotency("fixture-person", "morning_brief", "2031-05-04"),
                         uuid5(NAMESPACE_URL, f"{persisted_keys.PROACTIVE_PREFIX}/fixture-person/morning_brief/2031-05-04"))

    def test_in_flight_retry_replays_the_same_key_after_retirement(self):
        event_id = "web:fixture-retry-event"
        request_id = uuid4()
        keys = {
            "research-event": matrix_research.event_key(event_id),
            "research-web": me_api.web_research_event("fixture-person", request_id),
            "snooze": me_api.planner_snooze_key("fixture-person", 7),
            "brief": proactive.brief_idempotency("fixture-person", "weekly_digest", "2031-05-04"),
            "shadow": shadow._request_key(event_id),
        }
        for name, first in keys.items():
            with self.subTest(name=name):
                second = {
                    "research-event": matrix_research.event_key(event_id),
                    "research-web": me_api.web_research_event("fixture-person", request_id),
                    "snooze": me_api.planner_snooze_key("fixture-person", 7),
                    "brief": proactive.brief_idempotency("fixture-person", "weekly_digest", "2031-05-04"),
                    "shadow": shadow._request_key(event_id),
                }[name]
                self.assertEqual(first, second)
