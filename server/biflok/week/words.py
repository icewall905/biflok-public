"""What Week Desk says. Everything is written from a week that is already hidden for its reader."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime
import json
from typing import Any

MAX_QUESTIONS = 3
SUMMARY_SYSTEM = (
    "You write the opening of a household's weekly overview: one or two short, plain sentences about "
    "what makes this week busy or easy. Use only what is given. Dinners marked suggested or open are "
    "not decided: never say they are planned. Do not ask questions, give advice or repeat the list of "
    "duties. An event without a title is private: say only that the person is busy.\n"
    'Shape: {"summary":""}\n'
)


def clock(moment: str | datetime) -> str:
    value = datetime.fromisoformat(moment) if isinstance(moment, str) else moment
    return value.strftime("%H:%M")


def day_words(value: date | str) -> str:
    day = date.fromisoformat(value) if isinstance(value, str) else value
    return f"{day:%A} {day.day} {day:%B}"


def joined(names: Sequence[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1] if names else "nobody"


def plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def duty_words(item: Mapping[str, Any], names: Mapping[str, str], reader: str | None = None) -> str:
    """One line about one day of a duty: "Pickup at 16:00: Mila"."""
    def who(key: str | None) -> str:
        return "you" if key is not None and key == reader else names.get(key or "", key or "nobody")

    person = who(item["person"])
    are = "are" if person == "you" else "is"
    says = {
        "assigned": person,
        "unconfirmed": f"{person}, but I can't see that calendar",
        "conflict": f"{person}, who {are} busy then",
        "proposed": f"nobody yet, {person} {are} free",
        "uncovered": "nobody is free",
        "unknown": "I can't tell who is free",
        "skipped": "not this time",
    }[item["state"]]
    return f"{item['title']} at {clock(item['start'])}: {says}"


def question_words(question: Mapping[str, Any], reader: str | None = None) -> str:
    """The question and how to answer it in a message."""
    code = f"W{question['id']}"
    when = f"{question['title']} on {day_words(question['day'])} at {clock(question['start'])}"
    if question["kind"] == "take":
        return f"{when}: can you take it? Reply {code} yes, or {code} no."
    if question["kind"] == "cover":
        skip = f", or {code} skip if it isn't needed" if len(question["approvers"]) == 1 else \
            f", or {code} skip (it is skipped when everybody says so)"
        return f"{when}: who takes it? Reply {code} me{skip}."
    return (f"{when} is yours. Put it in your calendar and remind you 30 minutes before? "
            f"Reply {code} both, {code} calendar, {code} reminder or {code} no.")


def dinners_words(view: Mapping[str, Any]) -> str | None:
    states = [day["dinner"]["state"] for day in view["days"] if day["dinner"]]
    if not states:
        return None
    parts = [f"{states.count('chosen')} chosen"]
    if states.count("suggested"):
        parts.append(f"{states.count('suggested')} suggested by Hale, not decided")
    parts.append(f"{states.count('open')} open")
    return "Dinners: " + ", ".join(parts) + "."


def busy_minutes(day: Mapping[str, Any]) -> int:
    return sum(int((datetime.fromisoformat(event["end"]) - datetime.fromisoformat(event["start"])).total_seconds()
                   // 60) for event in day["events"] if not event["all_day"])


def draft(view: Mapping[str, Any], questions: Sequence[Mapping[str, Any]], reader: str,
          summary: str | None = None) -> str | None:
    """The Sunday message, or None when there is nothing to tell."""
    days = view["days"]
    names = {person["key"]: person["name"] for person in view["people"]}
    chosen = any(day["dinner"] and day["dinner"]["state"] != "open" for day in days)
    if not chosen and not any(day["events"] or day["duties"] for day in days):
        return None
    lines = [f"The week from {day_words(days[0]['date'])} to {day_words(days[-1]['date'])}."]
    if summary:
        lines.append(summary)
    lines.extend(view["problems"])
    # What needs an answer comes before the rest, because a long message is cut at its end.
    asked = {(question["duty_id"], question["day"]) for question in questions}
    lines.extend([
        f"{day_words(day['date'])}, {duty_words(item, names, reader)}." for day in days for item in day["duties"]
        if item["state"] in ("conflict", "uncovered", "proposed") and (item["duty_id"], item["day"]) not in asked][:3])
    lines.extend(question_words(question, reader) for question in questions[:MAX_QUESTIONS])
    if len(questions) > MAX_QUESTIONS:
        lines.append(f"{plural(len(questions) - MAX_QUESTIONS, 'more question')} on the Week page.")
    for day in days:
        if day["dinner"] and day["dinner"]["nobody_home"]:
            lines.append(f"{day_words(day['date'])}: {day['dinner']['name']} is chosen, but nobody is home to make it.")
    if words := dinners_words(view):
        lines.append(words)
    busiest = max(days, key=busy_minutes)
    if busy_minutes(busiest):
        lines.append(f"Busiest day: {day_words(busiest['date'])}.")
    return "\n".join(lines)


async def summary(state: Any, view: Mapping[str, Any]) -> str | None:
    """A sentence or two from the model, or None when it does not answer."""
    # calendar_api reaches the conversation, which reaches this module through its tools.
    from ..calendar_api import DATA_RULE, ModelUnavailable, _text, model_json

    try:
        answer = await model_json(state, SUMMARY_SYSTEM + DATA_RULE, json.dumps(
            {"people": view["people"], "days": view["days"]}, ensure_ascii=False)[:20_000],
            detail="week", max_tokens=300, usage_kind="bee", usage_agent="planner")
    except ModelUnavailable:
        return None
    return _text(answer.get("summary"), 300) or None
