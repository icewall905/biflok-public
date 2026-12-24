"""Turn labels: what the household said a turn was, and the private case file they build."""

import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from biflok import turn_labels
from biflok.conversation import Turn, TurnTrace

CASE_FILE = "eval/local/household-routing-labelled.json"


def voice_turn(**overrides) -> dict:
    row = {
        "id": 412,
        "input": "Oh, there's a guy on the stairs.",
        "silent": None,
        "satellite_id": "assist_satellite.living_room",
        "area_id": "living_room",
        "language": "en",
        "speaker_status": "unknown",
        "label": "overheard",
        "labelled_by": "voice",
        "labelled_at": None,
        "lane": "silent",
        "reason": "classifier_ignore",
    }
    row.update(overrides)
    return row


class CaseTests(unittest.TestCase):
    def test_a_labelled_voice_turn_becomes_a_replay_case(self):
        case = turn_labels.case_from_row(voice_turn())
        self.assertEqual(case["id"], "turn-412")
        self.assertEqual(case["label"], "overheard")
        self.assertEqual(case["input"], {
            "text": "Oh, there's a guy on the stairs.", "voice": True,
            "area": "living_room", "language": "en", "speaker_status": "unknown",
        })
        self.assertEqual(case["observed"], {"lane": "silent", "reason": "classifier_ignore", "silent": None})
        self.assertEqual(case["satellite"], "assist_satellite.living_room")

    def test_the_case_records_that_the_assistant_answered(self):
        case = turn_labels.case_from_row(voice_turn(label="addressed", silent="false",
                                                    lane="tier1", reason="keyword"))
        self.assertFalse(case["observed"]["silent"])
        self.assertEqual(case["label"], "addressed")

    def test_a_typed_turn_and_an_unretained_turn_are_not_cases(self):
        self.assertIsNone(turn_labels.case_from_row(voice_turn(satellite_id=None)))
        self.assertIsNone(turn_labels.case_from_row(voice_turn(input=None)))


class CaseFileTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "eval" / "local" / "household-routing-labelled.json"

    def test_a_new_case_is_appended_once(self):
        case = turn_labels.case_from_row(voice_turn())
        self.assertEqual(turn_labels.append_cases(self.path, [case]), 1)
        self.assertEqual(turn_labels.append_cases(self.path, [case]), 0)
        self.assertEqual(json.loads(self.path.read_text()), [case])

    def test_a_later_label_does_not_rewrite_the_case_it_already_holds(self):
        turn_labels.append_cases(self.path, [turn_labels.case_from_row(voice_turn())])
        relabelled = turn_labels.case_from_row(voice_turn(label="addressed"))
        self.assertEqual(turn_labels.append_cases(self.path, [relabelled]), 0)
        self.assertEqual(json.loads(self.path.read_text())[0]["label"], "overheard")

    def test_the_case_file_stays_private_to_its_owner(self):
        turn_labels.append_cases(self.path, [turn_labels.case_from_row(voice_turn())])
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_a_file_of_something_else_is_refused(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text('{"case": 1}')
        with self.assertRaises(ValueError):
            turn_labels.append_cases(self.path, [turn_labels.case_from_row(voice_turn())])
        self.assertEqual(self.path.read_text(), '{"case": 1}')


class ExportLoopTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_deployment_that_names_no_case_file_exports_nothing(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(turn_labels.case_path())
            loop = turn_labels.LabelExportLoop(object())
            self.assertEqual(await loop.run_once(), 0)

    async def test_the_case_file_comes_from_the_environment(self):
        with patch.dict(os.environ, {turn_labels.CASES_ENV: CASE_FILE}):
            self.assertEqual(turn_labels.case_path(), Path(CASE_FILE))

    async def test_the_loop_runs_once_an_interval_and_stops_when_asked(self):
        loop = turn_labels.LabelExportLoop(object(), path=None, interval_seconds=0.01)
        stopping = asyncio.Event()

        async def stop() -> None:
            await asyncio.sleep(0.03)
            stopping.set()

        await asyncio.gather(loop.run(stopping), stop())
        self.assertTrue(stopping.is_set())


if __name__ == "__main__":
    unittest.main()


class FeedbackCommandTests(unittest.TestCase):
    def test_a_spoken_verdict_names_the_turn_before_it(self):
        for said in ("Mycroft, that wasn't for you", "that was not for you.", "I wasn't talking to you",
                     "Nobody was talking to you", "you weren't supposed to hear that"):
            self.assertEqual(turn_labels.feedback_command(said), "overheard", said)

    def test_the_household_can_say_it_should_have_answered(self):
        for said in ("Mycroft, you should have answered that", "that was for you",
                     "you should've answered that one", "you should have answered it"):
            self.assertEqual(turn_labels.feedback_command(said), "addressed", said)

    def test_a_sentence_that_is_not_a_verdict_labels_nothing(self):
        for said in ("Turn the kitchen lights off", "that was for you to decide, not me",
                     "the book isn't for you", "nobody was talking to you about the parcel",
                     "I wasn't talking to you about the parcel tomorrow then", ""):
            self.assertIsNone(turn_labels.feedback_command(said), said)


class FeedbackReplyTests(unittest.IsolatedAsyncioTestCase):
    async def reply(self, text, *, previous=412, satellite="assist_satellite.office"):
        turn = Turn(text=text, satellite_id=satellite)
        trace = TurnTrace(retain_messages=True)
        saved = []

        async def previous_at(engine, where):
            return previous

        async def label(engine, turn_id, verdict, actor):
            saved.append((turn_id, verdict, actor))
            return {"turn_id": turn_id, "label": verdict}

        with (
            patch.object(turn_labels, "previous_at", previous_at),
            patch.object(turn_labels, "label", label),
        ):
            answer = await turn_labels.feedback_reply(turn, SimpleNamespace(db=object()), trace)
        return answer, saved, trace

    async def test_the_previous_turn_at_the_satellite_is_labelled_overheard(self):
        answer, saved, trace = await self.reply("Mycroft, that wasn't for you")
        self.assertEqual(answer, turn_labels.OVERHEARD_REPLY)
        self.assertEqual(saved, [(412, "overheard", turn_labels.VOICE_ACTOR)])
        self.assertEqual(trace.spans[-1]["stage"], "label.feedback")
        self.assertEqual(trace.spans[-1]["outcome"], "overheard")
        self.assertEqual(trace.diagnostics[-1], {"stage": "label.feedback", "turn": 412, "label": "overheard"})

    async def test_the_opposite_verdict_labels_the_turn_addressed(self):
        answer, saved, _ = await self.reply("you should have answered that")
        self.assertEqual(answer, turn_labels.ADDRESSED_REPLY)
        self.assertEqual(saved, [(412, "addressed", turn_labels.VOICE_ACTOR)])

    async def test_a_satellite_with_no_earlier_turn_has_nothing_to_label(self):
        answer, saved, trace = await self.reply("that wasn't for you", previous=None)
        self.assertEqual(answer, turn_labels.NOTHING_TO_LABEL)
        self.assertEqual(saved, [])
        self.assertEqual(trace.spans[-1]["outcome"], "no_turn")

    async def test_a_typed_turn_or_another_request_labels_nothing(self):
        self.assertEqual((await self.reply("that wasn't for you", satellite=None))[0], None)
        self.assertEqual((await self.reply("Turn the kitchen lights on"))[0], None)

    async def test_a_turn_without_a_database_labels_nothing(self):
        turn = Turn(text="that wasn't for you", satellite_id="assist_satellite.office")
        self.assertIsNone(await turn_labels.feedback_reply(turn, SimpleNamespace(db=None), TurnTrace()))
