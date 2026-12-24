"""Night School phase 0: the detectors, the sample and the judging."""

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest

from biflok.school import detect, measure
from biflok.school.detect import Record

NOW = datetime(2026, 12, 20, 18, 0, tzinfo=timezone.utc)


def turn(number: int = 1, *, after: float = 0, **values) -> Record:
    fields = {"id": number, "at": NOW + timedelta(seconds=after), "place": "assist_satellite.office",
              "said": "What is the weather tomorrow?", "reply": "Rain, six degrees.", "outcome": "ok",
              "duration_ms": 1200.0}
    return Record(**{**fields, **values})


def lamp(action: str, status: str = "applied") -> list[dict]:
    return [{"stage": "tool.light_control", "status": status, "target": "light.office",
             "arguments": json.dumps({"entity_id": "light.office", "action": action})}]


def causes(*records: Record) -> list[list[str]]:
    return [[signal.cause for signal in item.signals] for item in detect.findings(records)]


class DetectorTests(unittest.TestCase):
    def test_an_ordinary_turn_has_no_signal(self):
        self.assertEqual(causes(turn(spans=[{"stage": "route.fast", "outcome": "no_match"},
                                            {"stage": "prefill", "outcome": "failed"}])), [[]])

    def test_a_failed_turn_and_a_failed_step_are_named(self):
        self.assertEqual(causes(turn(outcome="timeout", spans=[
            {"stage": "tool.light_control", "outcome": "unverified"},
            {"stage": "route.conversation", "outcome": "unavailable"},
            {"stage": "tool_claim", "outcome": "retried"}])),
            [["failed:timeout", "step:tool.light_control:unverified", "router_away", "false_claim:retried"]])

    def test_a_turn_the_person_ended_did_not_fail(self):
        self.assertEqual(causes(turn(outcome="disconnected")), [[]])

    def test_a_slow_turn_names_its_slowest_step(self):
        self.assertEqual(causes(turn(duration_ms=9000, spans=[
            {"stage": "turn", "outcome": "ok", "duration_ms": 9000},
            {"stage": "first_reply_token", "outcome": "ok", "duration_ms": 8500},
            {"stage": "tool.web_search", "outcome": "read", "duration_ms": 5000},
            {"stage": "model", "outcome": "ok", "duration_ms": 900}])), [["slow:tool.web_search"]])

    def test_the_next_words_can_correct_or_repeat_a_turn(self):
        self.assertEqual(causes(turn(1), turn(2, after=20, said="No, that is wrong"))[0], ["corrected"])
        self.assertEqual(causes(turn(1), turn(2, after=20, said="I said the weather"))[0], ["corrected"])
        self.assertEqual(causes(turn(1), turn(2, after=20, said="what is the weather tomorrow"))[0], ["repeated"])

    def test_other_places_later_words_and_short_commands_say_nothing(self):
        self.assertEqual(causes(turn(1), turn(2, after=20, place="assist_satellite.kitchen"))[0], [])
        self.assertEqual(causes(turn(1), turn(2, after=90))[0], [])
        self.assertEqual(causes(turn(1, said="volume up"), turn(2, after=5, said="volume up"))[0], [])

    def test_a_lamp_put_back_within_a_minute_was_not_wanted(self):
        self.assertEqual(causes(turn(1, said="Lights on", diagnostics=lamp("on")),
                                turn(2, after=15, said="Turn it off", diagnostics=lamp("off")))[0], ["undone"])
        self.assertEqual(causes(turn(1, said="Lights on", diagnostics=lamp("on", "unverified")),
                                turn(2, after=15, said="Turn it off", diagnostics=lamp("off")))[0], [])

    def test_labels_and_marks_count(self):
        self.assertEqual(causes(turn(label="overheard")), [["answered_overheard"]])
        self.assertEqual(causes(turn(label="overheard", silent=True)), [[]])
        self.assertEqual(causes(turn(label="addressed", silent=True, marked=True)), [["marked", "ignored_person"]])

    def test_admitting_failure_counts_in_both_languages(self):
        self.assertEqual(causes(turn(reply="I couldn\u2019t reach the lamp.")), [["gave_up"]])
        self.assertEqual(causes(turn(reply="Jeg kunne ikke finde den.")), [["gave_up"]])

    def test_mail_and_health_turns_are_left_out_and_are_not_what_followed(self):
        private = turn(2, after=10, said="No, that is wrong", spans=[{"stage": "tool.mail.search", "outcome": "error"}])
        self.assertEqual(causes(turn(1), private), [[]])
        self.assertEqual(causes(turn(diagnostics=[{"stage": "tool.health.log"}])), [])

    def test_broken_arguments_do_not_stop_it(self):
        rows = [{**lamp("on")[0], "arguments": "{\"entity"}, {**lamp("on")[0], "arguments": "[1]"}]
        self.assertEqual(detect.switches(turn(diagnostics=rows)), {})


class MeasureTests(unittest.TestCase):
    def data(self, flagged: int = 6, clean: int = 6, size: int = 8) -> dict:
        rows = [turn(number, after=number * 100, outcome="timeout") for number in range(flagged)]
        rows += [turn(100 + number, after=10_000 + number * 100) for number in range(clean)]
        return measure.sample(detect.findings(rows), size)

    def test_the_sample_is_half_flagged_and_keeps_the_whole_counts(self):
        data = self.data()
        self.assertEqual((data["turns"], data["flagged"], data["causes"]), (12, 6, {"failed:timeout": 6}))
        self.assertEqual(sum(bool(item["causes"]) for item in data["cases"]), 4)
        self.assertEqual(len(data["cases"]), 8)
        self.assertEqual(data, self.data())

    def test_a_turn_is_shown_without_saying_it_was_flagged(self):
        item = measure.case(detect.findings([turn(outcome="timeout", reply="Hi \x1b[31mred")])[0])
        shown = measure.show(item, 1, 1)
        self.assertNotIn("timeout", shown)
        self.assertNotIn("\x1b", shown)
        self.assertIn("What is the weather tomorrow?", shown)

    def test_judging_stops_goes_on_and_is_kept_private(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "turns.json"
            path.write_text(json.dumps(self.data()), encoding="utf-8")
            answers = iter(["what", "y", "q"])
            data = measure.judge(path, lambda _: next(answers), lambda _: None)
            self.assertEqual(measure.score(data).left, 7)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            asked = []
            data = measure.judge(path, lambda question: asked.append(question) or "n", lambda _: None)
            self.assertEqual((len(asked), measure.score(data).left), (7, 0))
            self.assertEqual(os.listdir(folder), ["turns.json"])

    def test_the_score_weighs_both_halves(self):
        data = self.data(flagged=10, clean=30, size=20)
        for item in data["cases"]:
            item["verdict"] = "mistake" if item["causes"] else "fine"
        next(item for item in data["cases"] if not item["causes"])["verdict"] = "mistake"
        result = measure.score(data)
        self.assertEqual((result.precision, result.miss_rate, result.causes), (1.0, 0.1, 1))
        self.assertAlmostEqual(result.mistake_rate, 0.25 + 0.1 * 0.75)
        self.assertFalse(result.passed)
        self.assertIn("Gate: failed", result.report())

    def test_an_unsure_answer_counts_for_neither_side(self):
        data = self.data()
        for item in data["cases"]:
            item["verdict"] = "unsure"
        result = measure.score(data)
        self.assertEqual((result.judged_flagged, result.judged_clean, result.left), (0, 0, 0))


if __name__ == "__main__":
    unittest.main()
