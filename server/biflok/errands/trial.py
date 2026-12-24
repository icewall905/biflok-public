"""Phase 0 of Errands: do ten real errands give useful, sourced results?

Reading only: public searches and pages, no account, no message, nothing written outside ``--dir``.
Requests go to a local model; only the search words and page addresses leave the house.

    python -m biflok.errands.trial run errands.txt --dir ~/errands-trial --endpoint URL --model NAME --search URL
    python -m biflok.errands.trial judge --dir ~/errands-trial

``errands.txt`` holds one errand on each line. ``run`` shows every brief first and asks about it, then works
alone; started again it skips what is finished. ``judge`` shows the results and counts them against the gate.
"""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import date
import hashlib
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import sys
import unicodedata
from typing import Any
from urllib.parse import urldefrag, urljoin

import httpx
from pydantic import SecretStr, ValidationError

from .. import llm, model_settings
from ..config import Backend
from ..tools import browser, web_fetch, web_search
from . import plan

TIMEOUT_SECONDS = 180.0
SEARCH_SECONDS = 20.0
SEARCH_RESULTS = 8
PAGE_LINKS = 60
# Waits before asking again while the model server is away, for example restarting.
AWAY_SECONDS = (5.0, 20.0, 60.0, 120.0)
# The gate of phase 0 in errands-plan/PLAN.md.
MIN_ERRANDS, MIN_USEFUL = 10, 6
ENDINGS = {
    "done": "found what was asked for", "gave_up": "stopped: the model saw nothing more to try",
    "out_of_steps": "stopped: no steps left", "no_progress": "stopped: nothing new in several steps",
    "model_failed": "stopped: the model gave no usable answers",
}


def printable(value: str) -> str:
    """Page text without control characters, so a page cannot drive the terminal."""
    return "".join(char if char == "\n" or unicodedata.category(char)[0] != "C" else " " for char in value)


class Anchors(HTMLParser):
    """The links of a page, for when there is no browser to list them."""

    def __init__(self, base: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base, self.links, self.href = base, {}, None
        self.words: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.close_link()
            self.href, self.words = dict(attrs).get("href"), []

    def handle_endtag(self, tag):
        if tag == "a":
            self.close_link()

    def handle_data(self, data):
        if self.href is not None:
            self.words.append(data)

    def close_link(self) -> None:
        href, self.href = self.href, None
        text = " ".join("".join(self.words).split())
        if not href or not text or len(self.links) >= PAGE_LINKS:
            return
        try:
            url = urldefrag(urljoin(self.base, href)).url
        except ValueError:
            return
        if url.startswith(("https://", "http://")) and url != self.base:
            self.links.setdefault(url, text[:160])


class PublicWeb:
    """The same guarded search, fetch and browser that Biflok's own tools use."""

    def __init__(self, client: httpx.AsyncClient, search_url: str, browser_url: str | None = None,
                 browser_token: str | None = None) -> None:
        self.client, self.browser_url, self.browser_token = client, browser_url, browser_token
        self.tool = web_search.web_search(client, search_url)

    async def search(self, query: str) -> list[plan.Link]:
        try:
            async with asyncio.timeout(SEARCH_SECONDS):
                output = await self.tool.handler(web_search.SearchArguments(query=query, limit=SEARCH_RESULTS))
        except ValidationError:
            raise LookupError("That search is too long or too short.") from None
        except (httpx.HTTPError, TimeoutError, ValueError):
            raise LookupError("The search service did not answer.") from None
        return [plan.Link(f"{row['title']} - {row['snippet']}", row["url"]) for row in output.data["results"]]

    async def open(self, url: str) -> plan.Page:
        if self.browser_url:
            page = await browser.render_page(self.client, self.browser_url, self.browser_token, url)
            links = [plan.Link(link["text"], link["href"]) for link in page["links"] if link["text"]]
        else:
            page = await web_fetch.fetch_page(self.client, url)
            links = await self.anchors(page["final_url"])
        return plan.Page(page["final_url"], page["title"], page["text"], tuple(links))

    async def anchors(self, url: str) -> list[plan.Link]:
        """Read the page once more for its links; every address is checked again before it is opened."""
        try:
            await web_fetch.approve(url)
            async with asyncio.timeout(web_fetch.TIMEOUT_SECONDS):
                response, body, _ = await web_fetch.download(self.client, url, web_fetch.DEFAULT_USER_AGENT)
        except (LookupError, httpx.HTTPError, TimeoutError):
            return []
        if not response.is_success:
            return []
        reader = Anchors(url)
        reader.feed(web_fetch.decode(body, response.encoding))
        reader.close_link()
        return [plan.Link(text, link) for link, text in reader.links.items()]


def model(client: httpx.AsyncClient, backend: Backend) -> plan.Ask:
    async def ask(messages: list[dict[str, str]]) -> str:
        for wait in (*AWAY_SECONDS, None):
            try:
                return await llm.complete(client, backend, messages, TIMEOUT_SECONDS, max_tokens=plan.OUTPUT_TOKENS,
                                          thinking=False)
            except llm.ModelError as error:
                away = error.reason == "transport_error" or error.reason.startswith("upstream_5")
                if wait is None or not away:
                    raise plan.Unusable(error.reason) from None
            await asyncio.sleep(wait)
        raise AssertionError("unreachable")
    return ask


def save(path: Path, record: dict[str, Any]) -> None:
    """A whole file or none, that only its owner can read."""
    part = path.with_name(path.name + ".part")
    with os.fdopen(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as out:
        json.dump(record, out, ensure_ascii=False, indent=1)
    part.replace(path)


def path_of(folder: Path, request: str) -> Path:
    return folder / f"{hashlib.sha256(request.encode()).hexdigest()[:16]}.json"


def requests_in(path: Path) -> list[str]:
    lines = (" ".join(row.split()) for row in path.read_text(encoding="utf-8").splitlines())
    return list(dict.fromkeys(row for row in lines if row and not row.startswith("#")))


def record_of(request: str, errand: plan.Errand) -> dict[str, Any]:
    findings = sorted(errand.findings, key=lambda one: (not one.fits(errand.brief), one.fails()))
    return {"request": request, "brief": asdict(errand.brief), "ended": errand.ended, "steps": errand.steps,
            "findings": [{**asdict(one), "fits": one.fits(errand.brief), "fails": one.fails()} for one in findings],
            "log": errand.log, "dropped": dict(errand.dropped), "verdict": None}


def show_brief(brief: plan.Brief) -> str:
    lines = [f"Goal:  {brief.goal}", *(f"Must:  {must}" for must in brief.musts),
             *(f"Nice:  {wish}" for wish in brief.nice), f"Find:  {brief.wanted}"]
    return printable("\n".join(lines))


async def settle_brief(ask: plan.Ask, request: str, today: date, prompt: Callable[[str], str] | None,
                       say: Callable[[str], None]) -> plan.Brief | None:
    """The brief the person said yes to, or None to leave this errand out."""
    said: list[tuple[str, str]] = []
    asked = False
    while True:
        brief = await plan.make_brief(ask, request, today, said)
        if prompt is None:
            say(show_brief(brief))
            return brief
        if brief.questions and not asked:
            asked = True
            for question in brief.questions:
                if answer := (await asyncio.to_thread(prompt, f"{printable(question)} ")).strip():
                    said.append((question, answer))
            if said:
                continue
        say(show_brief(brief))
        word = (await asyncio.to_thread(prompt, "Enter = right, s = skip, or say what to change: ")).strip()
        if not word:
            return brief
        if word.casefold() == "s":
            return None
        said.append(("What should change?", word))


async def run(requests: list[str], folder: Path, ask: plan.Ask, web: plan.Web, today: date,
              prompt: Callable[[str], str] | None, say: Callable[[str], None], *,
              private_words: tuple[str, ...] = (), max_steps: int = plan.MAX_STEPS) -> int:
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    left = [request for request in requests if not path_of(folder, request).exists()]
    if len(left) < len(requests):
        say(f"{len(requests) - len(left)} already finished.")
    briefs: list[tuple[str, plan.Brief]] = []
    for request in left:
        say(f"\n> {printable(request)}")
        try:
            brief = await settle_brief(ask, request, today, prompt, say)
        except plan.Unusable as error:
            say(f"No brief: the model gave no usable answer ({error}).")
            continue
        if brief is not None:
            briefs.append((request, brief))
    for number, (request, brief) in enumerate(briefs, 1):
        say(f"\n[{number}/{len(briefs)}] {printable(request)}")
        errand = await plan.pursue(ask, web, brief, today, private_words=private_words, max_steps=max_steps,
                                   say=lambda words: say(printable(words)))
        # A model that was away says nothing about the errand: leave it for the next start.
        if errand.ended == "model_failed" and not errand.findings:
            say("  Not saved. Start again to retry it.")
            continue
        save(path_of(folder, request), record_of(request, errand))
        say(f"  {ENDINGS[errand.ended or '']}; {len(errand.fitting())} of {brief.wanted} meet every must-have")
    return len(briefs)


def show(record: dict[str, Any]) -> str:
    brief = record["brief"]
    lines = ["", "=" * 78, record["request"], f"{ENDINGS[record['ended']]} after {record['steps']} steps", "-" * 78]
    number = 0
    first: dict[int, str] = {}
    for finding in record["findings"]:
        state = "GONE" if finding["gone"] else "FITS" if finding["fits"] else "does not fit" if finding["fails"] \
            else "not fully checked"
        # Results saved before groups existed have none.
        group = finding.get("group") or -len(first) - 1
        if group in first:
            state += f", the same as {first[group]}: counted once"
        first.setdefault(group, finding["title"])
        lines.append(f"* {finding['title']}  [{state}]\n  {finding['url']}")
        for fact in finding["facts"]:
            number += 1
            about = "" if fact["must"] is None else \
                f" ({'meets' if fact['meets'] else 'fails'}: {brief['musts'][fact['must'] - 1]})"
            lines.append(f"  {number}. {fact['text']}{about}\n     \"{fact['quote']}\"")
            if fact["source"] != finding["url"]:
                lines.append(f"     from {fact['source']}")
        seen = {fact["must"] for fact in finding["facts"]}
        lines += [f"  ?  not found out: {must}" for n, must in enumerate(brief["musts"], 1) if n not in seen]
    if not record["findings"]:
        lines.append("Nothing was found.")
    return printable("\n".join(lines))


@dataclass(frozen=True)
class Score:
    judged: int
    useful: int
    wrong: int
    facts: int

    def gate(self) -> str:
        if self.wrong:
            return "fail (a fact is not supported by its source)"
        # Enough misses decide it early; enough hits still wait for all ten.
        if self.judged - self.useful > MIN_ERRANDS - MIN_USEFUL and self.judged <= MIN_ERRANDS:
            return f"fail (fewer than {MIN_USEFUL} of {MIN_ERRANDS} can be useful)"
        if self.judged < MIN_ERRANDS:
            return f"not enough ({self.judged} of {MIN_ERRANDS} errands judged)"
        return "pass" if self.useful * MIN_ERRANDS >= MIN_USEFUL * self.judged else "fail (too few were useful)"

    def report(self) -> str:
        return (f"Errands judged     {self.judged}\nUseful             {self.useful}   (at least {MIN_USEFUL} of "
                f"{MIN_ERRANDS})\nFacts shown        {self.facts}\nUnsupported facts  {self.wrong}   (must be 0)\n"
                f"Gate: {self.gate()}")


def score(records: list[dict[str, Any]]) -> Score:
    judged = [record for record in records if record["verdict"]]
    return Score(len(judged), sum(record["verdict"]["useful"] for record in judged),
                 sum(record["verdict"]["wrong"] for record in judged),
                 sum(len(finding["facts"]) for record in judged for finding in record["findings"]))


def judge(folder: Path, prompt: Callable[[str], str], say: Callable[[str], None]) -> Score:
    files = [(path, json.loads(path.read_text(encoding="utf-8"))) for path in sorted(folder.glob("*.json"))]

    def answer(question: str, good: Callable[[str], bool]) -> str:
        while True:
            word = prompt(question).strip().casefold()
            if word == "q":
                raise EOFError
            if good(word):
                return word

    try:
        for path, record in files:
            if record["verdict"]:
                continue
            say(show(record))
            facts = sum(len(finding["facts"]) for finding in record["findings"])
            wrong = int(answer("How many facts does their page not support? (number, q = stop) ",
                               lambda word: bool(re.fullmatch(r"[0-9]{1,3}", word)) and int(word) <= facts)
                        ) if facts else 0
            useful = answer("Was this useful to you? (y/n, q = stop) ", lambda word: word in {"y", "n"}) == "y"
            record["verdict"] = {"useful": useful, "wrong": wrong}
            save(path, record)
    except EOFError:
        say("\nStopped. Start again to go on.")
    return score([record for _, record in files])


def arguments(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    running = commands.add_parser("run", help="work on the errands in a file")
    running.add_argument("errands", type=Path, help="a text file with one errand on each line")
    running.add_argument("--endpoint", required=True, help="local model address, with its /v1")
    running.add_argument("--model", required=True)
    running.add_argument("--search", default=os.environ.get("BIFLOK_WEB_SEARCH_URL"), help="SearXNG address")
    running.add_argument("--browser", default=os.environ.get("BIFLOK_BROWSER_URL"),
                         help="browserless address; without one, pages built by scripts are mostly empty. "
                              "Its token is read from BIFLOK_BROWSER_TOKEN")
    running.add_argument("--private-word", action="append", default=[], metavar="WORD",
                         help="a name or street that must never be in a search (repeatable)")
    running.add_argument("--steps", type=int, default=plan.MAX_STEPS, help="most steps for one errand")
    running.add_argument("--yes", action="store_true", help="take every brief as it is, without asking")
    judging = commands.add_parser("judge", help="look at the results and count them")
    for command in (running, judging):
        command.add_argument("--dir", type=Path, required=True, help="folder for the results")
    args = parser.parse_args(argv)
    if args.command == "run" and not args.search:
        parser.error("--search or BIFLOK_WEB_SEARCH_URL is needed")
    if args.command == "run" and args.steps < 1:
        parser.error("--steps must be at least 1")
    return args


async def main(argv: list[str] | None = None) -> int:
    args = arguments(argv)
    if args.command == "judge":
        print("\n" + judge(args.dir, input, print).report())
        return 0
    key = os.environ.get("BIFLOK_EVAL_API_KEY")
    backend = Backend(url=args.endpoint, model=args.model, api_key=SecretStr(key) if key else None,
                      disable_thinking=True)
    if not model_settings.is_local_endpoint(backend.url):
        print("This model is not at a local address, so your errands are not sent to it.", file=sys.stderr)
        return 2
    requests = requests_in(args.errands)
    if not requests:
        print("No errands in that file.", file=sys.stderr)
        return 2
    # ``llm.complete`` keeps the time; httpx's own 5 seconds would cut a busy model off.
    async with (httpx.AsyncClient(trust_env=False, timeout=None) as inside,
                httpx.AsyncClient(trust_env=False, timeout=SEARCH_SECONDS) as outside):
        web = PublicWeb(outside, args.search, args.browser, os.environ.get("BIFLOK_BROWSER_TOKEN"))
        try:
            await run(requests, args.dir, model(inside, backend), web, date.today(), None if args.yes else input,
                      lambda words: print(words, flush=True), private_words=tuple(args.private_word),
                      max_steps=args.steps)
        except EOFError:
            print("\nStopped.")
            return 1
    print(f"\nNext: python -m biflok.errands.trial judge --dir {args.dir}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
