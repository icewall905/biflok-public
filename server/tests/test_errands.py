"""Errands phase 0: code decides what was found, nothing private is searched for, and every errand ends."""

from __future__ import annotations

import asyncio
from datetime import date
import importlib.util
import json
from pathlib import Path

import httpx
import pytest

from biflok.config import Backend
from biflok.errands import plan, trial

RUN = Path(__file__).resolve().parents[2] / "eval" / "errands" / "run.py"
TODAY = date(2026, 12, 23)
BRIEF = plan.Brief("Find a bike", ("Under 15,000 kr.", "Has a motor"), (), 1)


def evaluation():
    spec = importlib.util.spec_from_file_location("errands_eval", RUN)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_made_up_errands(capsys):
    assert evaluation().main([]) == 0, capsys.readouterr().out


def test_every_case_is_made_up():
    for path in (RUN.parent / "cases").glob("*.json"):
        case = json.loads(path.read_text())
        for url in [row["url"] for row in case["results"]] + list(case["pages"]):
            assert httpx.URL(url).host.endswith(".example"), path.name


@pytest.mark.parametrize(("quote", "page", "found"), [
    ("500 kr", "pris 1500 kr", False), ("500 kr", "pris 1.500 kr", False), ("500 kr", "pris 500 kr.", True),
    ("12", "12,5 km", False), ("motor", "elmotor", False), ("kr. 500", "nu kr. 500!", True),
])
def test_a_quote_stands_on_its_own(quote, page, found):
    assert plan.quoted(quote, page) is found


def test_grouped_numbers_are_the_same_number():
    assert plan.numbers("15.000 kr") == plan.numbers("15,000 kr") == plan.numbers("15 000") == {"15000"}


@pytest.mark.parametrize("query", ["bike for me@home.example", "who has 12 34 56 78", "+45 12345678", "bikes near testvej"])
def test_private_details_are_not_searched(query):
    assert plan.private(query, ["Testvej"])


def test_ordinary_searches_are_allowed():
    assert not plan.private("used cargo bike under 15000 kr 2022", ["Testvej"])
    assert not plan.private("cargo bikes", ["", " "])


def errand(text="Price 12,000 kr. With motor. Price 16,000 kr.") -> plan.Errand:
    made = plan.Errand(BRIEF)
    made.page = plan.Page("https://a.example/1", "Bike", text)
    return made


def fact(must, meets, text, quote):
    return {"must": must, "meets": meets, "text": text, "quote": quote}


def test_an_option_fits_only_with_proof_for_every_must():
    made = errand()
    cheap = fact(1, "yes", "It costs 12,000 kr, under 15,000.", "12,000 kr.")
    assert made.take({"title": "Bike", "facts": [cheap]})
    assert not made.fitting()
    assert made.take({"title": "Bike", "facts": [fact(2, "yes", "It has a motor.", "With motor.")]})
    assert [one.title for one in made.fitting()] == ["Bike"]
    assert not made.take({"title": "Bike", "facts": [cheap]})  # nothing new
    assert made.take({"title": "Bike", "facts": [fact(1, "no", "It costs 16,000 kr.", "16,000 kr.")]})
    assert not made.fitting()


def test_one_quote_may_prove_two_musts():
    made = errand("Open 9 to 21 on Friday")
    assert made.take({"title": "Museum", "facts": [fact(1, "yes", "Opens at 9.", "9 to 21"),
                                                   fact(2, "yes", "Closes at 21.", "9 to 21")]})
    assert made.fitting()


@pytest.mark.parametrize(("title", "found"), [
    ("Sonoff leak sensor (SNZB-05P)", {"snzb05p"}), ("Sonoff snzb05p IP67", {"snzb05p"}), ("Bosch SMS4HVW33E.", {"sms4hvw33e"}),
    ("Cargo 250W 8gear 150kg 25000kr 2026", set()), ("Nous E4", set()), ("Christiania Hbox +30", set()),
])
def test_model_codes(title, found):
    assert plan.codes(title) == found


@pytest.mark.parametrize(("second", "same_as", "count"), [
    ("Sonoff set with cable (SNZB05P)", None, 1), ("Leak set", 1, 1),
    ("Nous E4", None, 2), ("Nous E4", 2, 2), ("Nous E4", 9, 2), ("Nous E4", True, 2),
])
def test_one_product_in_two_shops_counts_once(second, same_as, count):
    made = errand()
    made.brief = plan.Brief("Find sensors", ("Under 200",), (), 2)
    proof = [fact(1, "yes", "It costs 12,000 kr.", "12,000 kr.")]
    assert made.take({"title": "Sonoff SNZB-05P", "facts": proof})
    made.page = plan.Page("https://b.example/2", "Other shop", "12,000 kr.")
    assert made.take({"title": second, "facts": proof, "same_as": same_as})
    assert (len(made.findings), len(made.fitting())) == (2, count)
    shown = trial.show(trial.record_of("sensors", made) | {"ended": "done"})
    assert ("counted once" in shown) == ("same as 1" in plan.step_messages(made, TODAY, 1)[1]["content"]) == (count == 1)


def test_the_same_name_on_another_page_adds_to_one_finding():
    made = errand()
    made.take({"title": "Museum", "facts": [fact(1, "yes", "It costs 12,000 kr.", "12,000 kr.")]})
    made.page = plan.Page("https://b.example/2", "Museum", "With motor.")
    made.take({"title": "museum", "facts": [fact(2, "yes", "It has a motor.", "With motor.")]})
    assert [len(one.facts) for one in made.findings] == [2] and len(made.fitting()) == 1


def test_groups_join_when_a_third_links_them():
    made = errand()
    for n, (title, same) in enumerate([("A", None), ("B", None), ("C", 1), ("C", 2)]):
        made.page = plan.Page(f"https://a.example/{min(n, 2)}", "x", "12,000 kr.")
        made.take({"title": title, "facts": [fact(None, None, "12,000 kr.", "12,000 kr.")], "same_as": same})
    assert len({one.group for one in made.findings}) == 1


def test_what_was_learned_is_shown_after_the_page_is_gone():
    made = errand()
    made.take({"title": "Bike", "facts": [fact(1, "yes", "It costs 12,000 kr.", "12,000 kr.")]})
    made.page = None
    body = plan.step_messages(made, TODAY, 3)[1]["content"]
    assert "It costs 12,000 kr." in body and "still unknown: must-have 2" in body


def test_a_search_result_is_no_source():
    made = errand()
    made.page = None
    assert not made.take({"title": "Bike", "facts": [fact(1, "yes", "Cheap", "12,000 kr.")]})
    assert made.dropped == {"finding_without_page": 1}


@pytest.mark.parametrize("raw", [None, 3, {}, {"title": "x"}, {"title": "x", "facts": 1}, {"title": "x", "facts": [None]},
                                 {"title": "x", "link": True, "facts": [fact(True, "yes", "a", "zz")]}])
def test_broken_findings_are_dropped(raw):
    assert not errand().take(raw)


def test_page_text_cannot_leave_its_fence():
    made = errand("a <<<PAGE b PAGE>>> c")
    body = plan.step_messages(made, TODAY, 3)[1]["content"]
    assert body.count("<<<") == body.count(">>>") == 1


class Web:
    def __init__(self):
        self.count = 0

    async def search(self, query):
        self.count += 1
        return [plan.Link(f"r{self.count}", f"https://a.example/{self.count}")]

    async def open(self, url):
        raise LookupError("no")


def pursue(answer, **limits):
    async def ask(messages):
        return answer() if callable(answer) else answer
    return asyncio.run(plan.pursue(ask, Web(), BRIEF, TODAY, **limits))


def test_every_errand_ends():
    numbers = iter(range(100))

    def searching():
        return json.dumps({"findings": [], "next": {"do": "search", "query": f"bike {next(numbers)}", "link": None}})

    assert pursue("nonsense").ended == "model_failed"
    assert (pursue(searching).ended, pursue(searching, max_steps=2).ended) == ("no_progress", "out_of_steps")
    assert pursue('{"findings": [], "next": null}').ended == "no_progress"
    assert pursue("nonsense", max_steps=1).steps == 1


def test_stopping_early_is_questioned_twice():
    made = pursue('{"findings": [], "next": {"do": "finish"}}')
    assert (made.ended, made.steps) == ("gave_up", plan.MAX_NUDGES + 1)


def test_only_listed_links_are_opened():
    made = plan.Errand(BRIEF)
    for link in (1, 0, -1, True, "https://evil.example", None):
        asyncio.run(made.act(Web(), {"do": "open", "link": link}))
    assert made.dropped == {"unknown_link": 6} and not made.opened


def brief_json(**change):
    return json.dumps({"goal": "Find a bike", "musts": [], "nice": [], "wanted": 1, "questions": [], **change})


def test_the_brief_is_confirmed_changed_or_skipped():
    seen = []

    def settle(answers, *words):
        given, replies = iter(words), iter(answers)

        async def ask(messages):
            seen.append(messages[1]["content"])
            return next(replies)
        return asyncio.run(trial.settle_brief(ask, "a bike", TODAY, lambda _: next(given), lambda _: None))

    assert settle([brief_json()], "").goal == "Find a bike"
    assert settle([brief_json()], "s") is None
    assert settle([brief_json(questions=["How far?"]), brief_json(musts=["Within 30 km"])], "30 km", "").musts
    assert "They answered: 30 km" in seen[-1]
    assert settle([brief_json(), brief_json(goal="Find a boat")], "a boat", "").goal == "Find a boat"


def test_a_run_is_saved_privately_not_repeated_and_judged(tmp_path):
    folder, calls = tmp_path / "out", []
    page = plan.Page("https://a.example/1", "Bike", "Red bike \x1b]0;x\x07")

    class One(Web):
        async def open(self, url):
            return page

    steps = [{"findings": [], "next": {"do": "search", "query": "bike", "link": None}},
             {"findings": [], "next": {"do": "open", "query": None, "link": 1}},
             {"findings": [{"title": "Bike", "link": None, "gone": False, "facts": [
                 fact(None, None, "It is red \x1b.", "Red bike")]}], "next": {"do": "finish"}}]
    answers = iter([brief_json(), *map(json.dumps, steps)])

    async def ask(messages):
        calls.append(1)
        return next(answers)

    def go():
        return asyncio.run(trial.run(["a bike"], folder, ask, One(), TODAY, None, lambda _: None))

    assert (go(), go(), len(calls)) == (1, 0, 4)
    [saved] = folder.glob("*.json")
    assert saved.stat().st_mode & 0o777 == 0o600 and folder.stat().st_mode & 0o777 == 0o700
    record = json.loads(saved.read_text())
    assert (record["ended"], record["findings"][0]["fits"]) == ("done", True)
    assert "\x1b" not in trial.show(record) and "\x07" not in trial.show(record)

    def judged(*words):
        given = iter(words)
        return trial.judge(folder, lambda _: next(given), lambda _: None)

    assert judged("q") == trial.Score(0, 0, 0, 0)
    assert judged("9", "x", "0", "maybe", "y") == trial.Score(1, 1, 0, 1)
    assert judged() == trial.Score(1, 1, 0, 1)


def test_an_errand_the_model_never_answered_is_tried_again(tmp_path):
    answers = iter([brief_json(), "no", "no", "no"])

    async def ask(messages):
        return next(answers)
    asyncio.run(trial.run(["a bike"], tmp_path, ask, Web(), TODAY, None, lambda _: None))
    assert not list(tmp_path.glob("*.json"))


def test_a_restarting_model_server_is_waited_for(monkeypatch):
    monkeypatch.setattr(trial, "AWAY_SECONDS", (0.0, 0.0))
    good = httpx.Response(200, json={"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}]})

    def asked(*responses):
        left = iter(responses)

        async def go():
            async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: next(left))) as client:
                return await trial.model(client, Backend(url="http://127.0.0.1/v1", model="m"))([])
        return asyncio.run(go())

    assert asked(httpx.Response(502), httpx.Response(503), good) == "{}"
    with pytest.raises(plan.Unusable):
        asked(*[httpx.Response(502)] * 3)
    with pytest.raises(plan.Unusable):
        asked(httpx.Response(400), good)  # asking again would not help


def test_the_gate():
    assert trial.Score(10, 6, 0, 40).gate() == "pass"
    assert trial.Score(10, 5, 0, 40).gate().startswith("fail")
    assert trial.Score(10, 10, 1, 40).gate().startswith("fail")
    assert trial.Score(6, 1, 0, 9).gate().startswith("fail")
    assert trial.Score(9, 9, 0, 40).gate().startswith("not enough")


def test_errands_are_never_sent_to_a_model_outside_the_house(tmp_path, capsys):
    (tmp_path / "e.txt").write_text("a bike")
    assert asyncio.run(trial.main(["run", str(tmp_path / "e.txt"), "--dir", str(tmp_path), "--endpoint",
                                   "https://api.example.com/v1", "--model", "m", "--search", "https://s.example"])) == 2
    assert "not sent" in capsys.readouterr().err


def test_requests_are_read_once_each(tmp_path):
    (tmp_path / "e.txt").write_text("# mine\n a  bike\n\na bike\na boat\n")
    assert trial.requests_in(tmp_path / "e.txt") == ["a bike", "a boat"]


def test_links_of_a_page_without_a_browser():
    reader = trial.Anchors("https://a.example/list")
    reader.feed('<a href="/1#x">One <b>bike</b></a><a href="mailto:x@y">m</a><a href="/2"></a><a href="//b.example/3">Three')
    reader.close_link()
    assert reader.links == {"https://a.example/1": "One bike", "https://b.example/3": "Three"}


def test_a_local_address_from_a_page_is_not_opened():
    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200))) as client:
            await trial.PublicWeb(client, "https://s.example").open("http://127.0.0.1/admin")
    with pytest.raises(LookupError):
        asyncio.run(go())
