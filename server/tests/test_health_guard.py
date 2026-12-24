"""Health output guard (HB-16): one test per rule of n8n's Clean Output node (04 §4.8).

Pure tests: no database, no model, no network. Each test names the regression of
``reference/n8n-live/chat_cleanoutput.js`` it pins and fixes ``turn_date`` explicitly.
"""

from __future__ import annotations

import dataclasses
import unittest
from datetime import date

from biflok.health import guard as g

TODAY = date(2026, 12, 21)  # a Monday


def call(tool_id: str, *, ok: bool = True, result_ref: str = "", **args: object) -> g.ToolCallRecord:
    return g.ToolCallRecord(tool_id=tool_id, ok=ok, verified=False, args=dict(args),
                            result_ref=result_ref)


def food_log(day: str, *, verified: bool = True) -> g.ToolCallRecord:
    return g.ToolCallRecord("health.food_log", True, verified, {"meal": "dinner"},
                            f"entry #4812 {day}")


PARA = (
    "A warm bowl of lentil and tomato soup with crusty bread keeps dinner light and still "
    "leaves plenty of protein alongside the vegetables for the rest of the evening."
)


class RecordsAndResult(unittest.TestCase):
    def test_tool_call_record_fields_and_write_semantics(self):
        record = g.ToolCallRecord("health.food_log", True, True, {"date": "2026-12-21"}, "#4812")
        assert (record.tool_id, record.ok, record.verified) == ("health.food_log", True, True)
        assert record.args == {"date": "2026-12-21"} and record.result_ref == "#4812"
        assert record.write and record.write_ok
        # Read tools and foreign readers are never writes; a failed write is not a write_ok.
        assert not g.is_write("health.day_log") and not g.is_write("web.fetch")
        assert not g.is_write("health.report_detailed")  # a generated report only reads (HG-07)
        assert g.is_write("health.food_log") and g.is_write("health.meal_plan_set")
        assert g.ToolCallRecord("health.weight_log", False, False).write
        assert not g.ToolCallRecord("health.weight_log", False, False).write_ok
        with self.assertRaises(dataclasses.FrozenInstanceError):
            record.ok = False  # type: ignore[misc]

    def test_guard_result_shape(self):
        result = g.guard("A perfectly fine answer.", [], TODAY)
        assert isinstance(result, g.GuardResult)
        assert result.text == "A perfectly fine answer."
        assert result.retry_reason is None and result.notes == ()
        assert result.is_retry is False and result.can_retry and not result.wrote
        retry = g.guard("", [], TODAY)
        assert retry.text == "" and retry.retry_reason == "empty"
        assert "retry" in retry.note_kinds()


class MachineOutput(unittest.TestCase):
    """422955, 423171 and 428963 (2018-10-02/03): machine text is never a reply."""

    def test_router_json_is_rejected_as_machine(self):
        router = '{"agent": "generalist", "confidence": 0.75, "reason": "health"}'
        result = g.guard(router, [], TODAY)
        assert result.text == "" and result.retry_reason == "machine"
        assert "machine" in result.note_kinds()

    def test_tool_calls_text_is_a_leak(self):
        leak = 'Here you go <tool_calls>[{"index":0,"function":"dinner_proposal",'\
               '"arguments":{"date":"2026-12-21"}}]</tool_calls>'
        result = g.guard(leak, [], TODAY)
        assert result.text == "" and result.retry_reason == "leak"
        # The retry answers in words instead of another retry.
        after = g.guard(leak, [], TODAY, is_retry=True)
        assert after.retry_reason is None and after.text == g.LEAKED_CALL_TEXT

    def test_function_call_syntax_and_bare_arguments_pair_are_leaks(self):
        for leak in ('<function=dinner_proposal>{"date": "2026-12-21"}</function>',
                     '{"tool": "health.food_log", "arguments": {"meal": "dinner"}}',
                     'I will run {"tool": "health.food_log", "arguments": {"meal": "dinner"}} now'):
            result = g.guard(leak, [], TODAY)
            assert result.retry_reason == "leak", leak

    def test_one_json_object_per_line_is_rejected(self):
        lines = '{"tool":"save_food","arguments":{"meal":"lunch"}}\n'\
                '{"tool":"save_food","arguments":{"meal":"dinner"}}'
        result = g.guard(lines, [], TODAY)
        assert result.text == "" and result.retry_reason == "leak"

    def test_one_plain_json_line_per_line_is_machine(self):
        lines = '{"day": "2026-12-21", "kcal": 2100}\n{"day": "2026-12-20", "kcal": 1950}'
        result = g.guard(lines, [], TODAY)
        assert result.text == "" and result.retry_reason == "machine"

    def test_prose_starting_with_a_bracket_is_not_machine(self):
        result = g.guard("[/tmp/kcal.csv] is not what you want; ask me instead.", [], TODAY)
        assert result.text.startswith("[/tmp/kcal.csv]") and result.retry_reason is None


class UnwrapAndStrip(unittest.TestCase):
    def test_json_wrapped_prose_is_unwrapped(self):
        for field in ("message", "output", "answer", "reply"):
            wrapped = '{"%s": "Lentil soup is a good choice."}' % field
            result = g.guard(wrapped, [], TODAY)
            assert result.text == "Lentil soup is a good choice.", field
            assert "unwrapped" in result.note_kinds()
            assert result.wrote is False  # no tool record, so nothing was written

    def test_think_control_tokens_and_handoff_are_stripped(self):
        reply = ("The soup is a good choice.\n\n"
                 "<" "think>Thinking...<" "/think>\n"
                 "HANDOFF: to generalist\n{\"query\": \"x\"}\n"
                 "<|channel|>final<|channel|><|tool_call|>x<|tool_call|> ")
        result = g.guard(reply, [], TODAY)
        assert result.text == "The soup is a good choice."
        assert "control" in result.note_kinds()

    def test_handoff_block_alone_adds_control_note(self):
        result = g.guard('Keep this.\nHANDOFF: to generalist\n{"query": 1}', [], TODAY)
        assert result.text == "Keep this." and "control" in result.note_kinds()

    def test_unwrapped_claim_without_write_is_still_a_claim(self):
        result = g.guard('{"message": "I logged it as your dinner."}', [], TODAY)
        assert result.retry_reason == "claim"


class RepeatedRedraft(unittest.TestCase):
    def test_cut_at_first_duplicate_paragraph(self):
        # 422736: the same taco pitch five times, each with a stage direction.
        pitch = "\n\n".join([PARA, PARAPHRASE, PARA, PARA, PARA])
        result = g.guard(pitch, [], TODAY)
        assert result.text == "\n\n".join([PARA, PARAPHRASE])
        assert "redraft" in result.note_kinds()

    def test_short_paragraphs_are_not_cut(self):
        reply = "Good.\n\nFine.\n\nGood."
        assert g.guard(reply, [], TODAY).text == reply


PARAPHRASE = (
    "Roasted salmon with lemon, dill and new potatoes gives a quick weeknight plate; add "
    "steamed broccoli and a spoon of yoghurt sauce for balance."
)


class StageDirections(unittest.TestCase):
    def test_stage_direction_dropped_and_nothing_planned_note_added(self):
        reply = "Tacos with black beans and corn would be a fine dinner tonight.\n\n"\
                "(Proposing it on the board.)"
        result = g.guard(reply, [call("health.board")], TODAY)
        assert "Proposing" not in result.text
        assert result.text.startswith("Tacos with black beans")
        assert g.NOTHING_PLANNED_TEXT in result.text
        assert {"stage", "nothing_done"} <= set(result.note_kinds())

    def test_stage_direction_note_absent_after_a_successful_write(self):
        reply = "Added the shopping items for tacos.\n\n(I'm adding it to the list.)"
        result = g.guard(reply, [call("health.shopping", result_ref="+3 items", action="add")], TODAY)
        assert "(I'm adding it to the list.)" not in result.text
        assert "System check" not in result.text
        assert "stage" in result.note_kinds() and "nothing_done" not in result.note_kinds()

    def test_saving_stage_direction_gets_the_saved_note(self):
        result = g.guard("Voilà.\n\n(Logging it now.)", [], TODAY)
        assert g.NOTHING_SAVED_TEXT in result.text
        assert "nothing_done" in result.note_kinds()


class ClaimCheck(unittest.TestCase):
    """375176: "Logged it as your dinner" with no tool call at all."""

    def test_claim_without_write_asks_for_one_retry(self):
        result = g.guard("Logged it as your dinner.", [call("health.day_log")], TODAY)
        assert result.text == "" and result.retry_reason == "claim"
        assert result.is_retry is False and result.can_retry
        assert {"claim", "retry"} <= set(result.note_kinds())

    def test_claim_after_the_retry_becomes_honest(self):
        result = g.guard("I've logged it as your dinner.", [], TODAY, is_retry=True)
        assert result.retry_reason is None
        assert result.text.startswith(g.CLAIM_HONEST_TEXT)
        assert "logged" not in result.text.lower()
        assert "honest_claim" in result.note_kinds()

    def test_claim_backed_by_a_successful_write_is_left_alone(self):
        reply = "Logged it as your dinner, about 600 kcal."
        result = g.guard(reply, [food_log("2026-12-21")], TODAY)
        assert result.text == reply and result.retry_reason is None
        assert result.wrote and result.verified

    def test_failed_write_is_not_a_claim_backing(self):
        failed = g.ToolCallRecord("health.food_log", False, False, {"meal": "dinner"})
        assert g.guard("Saved it.", [failed], TODAY).retry_reason == "claim"

    def test_planned_claim_without_a_write_is_a_claim(self):
        result = g.guard("I planned dinners for the week on the board.", [], TODAY)
        assert result.retry_reason == "claim"

    def test_claimed_writes_need_a_write_and_ordinary_advice_does_not(self):
        assert g.guard("Added sugar should be limited; calcium is added to plant milks.",
                       [], TODAY).retry_reason is None
        assert g.guard("Added a 19/09 snack for you.", [], TODAY).retry_reason == "claim"

    def test_reporting_the_write_after_the_retry_drops_the_false_claim(self):
        reply = "Logging soup. I added it to Thursday."
        result = g.guard(reply, [], TODAY, is_retry=True)
        assert result.text.startswith(g.CLAIM_HONEST_TEXT)
        assert "Logging soup" in result.text and "I added it" not in result.text


class WrongDayWrite(unittest.TestCase):
    """2026-09-21: a new photo was logged to 19/09 and nobody caught it."""

    def test_write_on_another_day_says_so_visibly(self):
        result = g.guard("Done, that snack is in.", [food_log("2026-09-19")], TODAY)
        assert "📅 Saved on Sat 19/09, not today. Say so if that's wrong." in result.text
        assert "wrong_day" in result.note_kinds()
        assert result.retry_reason is None

    def test_today_and_non_food_writes_get_no_date_note(self):
        same_day = g.guard("Done.", [food_log("2026-12-21")], TODAY)
        other = g.guard("Done.", [call("health.weight_log", date="2026-09-19")], TODAY)
        assert "📅" not in same_day.text and "📅" not in other.text

    def test_reply_that_already_named_the_day_only_flags_not_today(self):
        result = g.guard("Added a 19/09 snack for you.", [food_log("2026-09-19")], TODAY)
        assert "19/09 snack" in result.text
        assert "📅 That was not today. Say so if that's wrong." in result.text

    def test_date_arg_is_read_when_the_result_has_none(self):
        record = g.ToolCallRecord("health.food_amend", True, True, {"date": "2026-12-20"})
        assert "Sun 20/12" in g.guard("Updated.", [record], TODAY).text

    def test_multiple_days_are_listed_in_order(self):
        calls = [food_log("2026-12-20"), food_log("2026-09-19")]
        assert "Saved on Sat 19/09, Sun 20/12" in g.guard("Done.", calls, TODAY).text


class EmptyAndFailed(unittest.TestCase):
    def test_empty_reply_asks_for_one_retry_then_apologises(self):
        first = g.guard("", [], TODAY)
        assert first.text == "" and first.retry_reason == "empty"
        after = g.guard("", [], TODAY, is_retry=True)
        assert after.text == g.APOLOGY_TEXT and after.retry_reason is None
        assert "fallback" in after.note_kinds()

    def test_failed_tools_then_empty_names_the_tools(self):
        # 412742: five log_food calls rejected, then an empty reply.
        calls = [g.ToolCallRecord("health.food_log", False, False) for _ in range(5)]
        first = g.guard("", calls, TODAY)
        assert first.retry_reason == "failed" and first.text == ""

    def test_retry_after_failed_tools_says_what_failed(self):
        # 412742/422730: every rejected tool is named and counted, writes and reads alike.
        calls = [g.ToolCallRecord("health.food_log", False, False) for _ in range(2)]
        calls.append(g.ToolCallRecord("health.food_search", False, False))
        after = g.guard("", calls, TODAY, is_retry=True)
        assert after.text == (
            "That did not go through - health.food_log and health.food_search were rejected "
            "3 times, so nothing was saved. Send it again and I will retry.")

    def test_failed_read_then_empty_says_it_could_not_look_it_up(self):
        calls = [g.ToolCallRecord("health.day_log", False, False)]
        after = g.guard("", calls, TODAY, is_retry=True)
        assert after.text == (
            "I could not look up that - health.day_log failed. Ask again and I will retry.")

    def test_single_failure_reads_once(self):
        calls = [g.ToolCallRecord("health.food_log", False, False)]
        after = g.guard("", calls, TODAY, is_retry=True)
        assert "health.food_log was rejected once" in after.text

    def test_no_second_retry_when_nothing_was_written_but_a_retry_ran(self):
        # A read-only turn that wrote nothing cannot be retried twice (n8n's rule).
        after = g.guard("", [], TODAY, is_retry=True)
        assert after.retry_reason is None and after.can_retry is False


class OneRetryOnly(unittest.TestCase):
    def test_a_written_turn_cannot_be_retried(self):
        result = g.guard("", [food_log("2026-12-21")], TODAY)
        assert result.can_retry is False and result.retry_reason is None
        # The second pass cannot double-log: with a write it answers, never retries.
        after = g.guard("", [food_log("2026-12-21")], TODAY, is_retry=True)
        assert after.retry_reason is None and after.text == g.APOLOGY_TEXT

    def test_retry_result_never_asks_again(self):
        for reply in ("", '{"agent":"generalist"}', "Logged it.", "<tool_calls>x</tool_calls>"):
            after = g.guard(reply, [], TODAY, is_retry=True)
            assert after.retry_reason is None and after.is_retry
            assert not after.can_retry and after.text
