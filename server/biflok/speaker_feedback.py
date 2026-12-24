"""Ask for receipt of a due timer or reminder through Home Assistant Assist."""

import asyncio
import re
from collections.abc import Mapping
from datetime import datetime
from typing import Literal

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

QUESTION = "/api/services/assist_satellite/ask_question?return_response"
ANSWER_ID = "received"
ANSWERS = ("yes", "yep", "yeah", "on it", "I'm on it", "got it", "okay", "ok", "done",
           "confirmed", "I heard it", "ja", "jep", "jeps", "modtaget")
# Words that, anywhere in a short reply, say the person heard the alert:
# "Yes I heard it", "I got you!", "Thanks", "Roger that", "Okay, coming".
_AFFIRMATIVE_WORDS = """
    yes yeah yea yep yup ya yah yas aye sure ok okay okey k alright allright right fine cool great perfect
    nice good got gotcha gotchu heard hear hearing understood understand noted copy copied roger thanks thank
    thx cheers ty ta confirm confirmed confirming acknowledged acknowledge ack received receive done coming
    absolutely definitely certainly indeed affirmative mhm mmhm mhmm mmhmm uhhuh awesome wonderful lovely
    ja jo jep jeps jamen javel okej okay modtaget hørt hører forstået tak fint godt klart selvfølgelig kommer
"""
AFFIRMATIVE = frozenset(_AFFIRMATIVE_WORDS.split())
NEGATIVE = re.compile(r"\b(?:no|nope|nah|not|didn'?t|don'?t|can'?t|cannot|won'?t|never|uhuh|nej|ikke|aldrig)\b")
# A leading "no" that is part of a friendly reply, not a denial.
NO_PROBLEM = re.compile(r"\bno (?:problem|worries|prob|biggie)\b|\bnej tak\b")
MAXIMUM_REPLY_WORDS = 12
QUESTION_TIMEOUT = 35
# Leave time to record a reply before another worker can handle a recovery pass.
LEASE_SECONDS = QUESTION_TIMEOUT + 10


def confirmation_text(job: Mapping, message: str) -> str:
    created, due = job.get("created_at"), job.get("due_at")
    if job["kind"] == "timer" and created is not None and due is not None:
        seconds = max(0, round((due - created).total_seconds()))
        label = str(job.get("message") or "").strip()
        name = label if "timer" in label.casefold().split() else f"{label} timer".strip()
        if seconds and seconds % 60 == 0:
            message = f"Your {seconds // 60}-minute {name} is up."
        elif seconds:
            message = f"Your {seconds}-second {name} is up."
    return f"{message.rstrip('.!?')}. Please confirm."


def affirmative(sentence: object) -> bool:
    """Whether a transcribed reply to "Please confirm." says the person heard it."""
    if not isinstance(sentence, str):
        return False
    spoken = re.sub(r"[-‐‑]", "", sentence.casefold().replace("’", "'"))
    words = re.findall(r"[\w']+", spoken)
    if not words or len(words) > MAXIMUM_REPLY_WORDS:
        return False
    if NEGATIVE.search(NO_PROBLEM.sub(" ", spoken)):
        return False
    return " on it " in f" {' '.join(words)} " or any(word.strip("'") in AFFIRMATIVE for word in words)


async def ask(client: httpx.AsyncClient, satellite: str, message: str) -> Literal["received", "missed", "unavailable"]:
    """Return whether the satellite matched an affirmative answer."""
    try:
        async with asyncio.timeout(QUESTION_TIMEOUT):
            response = await client.post(
                QUESTION, json={"entity_id": satellite, "question": message,
                                "answers": [{"id": ANSWER_ID, "sentences": list(ANSWERS)}]},
                timeout=QUESTION_TIMEOUT, follow_redirects=False,
            )
    except (TimeoutError, httpx.TimeoutException):
        return "missed"
    except httpx.HTTPError:
        return "unavailable"
    if response.status_code in {400, 401, 403, 404, 405}:
        return "unavailable"
    if not response.is_success:
        return "missed"
    try:
        body = response.json()
        answer = body.get("service_response") if isinstance(body, dict) else None
        if isinstance(answer, dict):
            match = answer.get(satellite, answer)
            if isinstance(match, dict) and (match.get("id") == ANSWER_ID
                                            or affirmative(match.get("sentence"))):
                return "received"
    except ValueError:
        pass
    return "missed"


async def begin(engine: AsyncEngine, job_id: int) -> datetime | None:
    async with engine.begin() as connection:
        return await connection.scalar(text("""
            UPDATE jobs SET speaker_prompt_until = now() + make_interval(secs => :seconds)
            WHERE id = :id AND status = 'delivered' AND speaker_prompt_until IS NULL
              AND acknowledged_at IS NULL
              AND COALESCE(notify_status, 'pending') IN ('pending', 'failed')
            RETURNING speaker_prompt_until
        """), {"id": job_id, "seconds": LEASE_SECONDS})


async def finish(engine: AsyncEngine, job_id: int, deadline: datetime, satellite: str, *,
                 received: bool) -> bool:
    async with engine.begin() as connection:
        return await connection.scalar(text("""
            UPDATE jobs SET speaker_prompt_until = now(),
                notify_status = CASE WHEN :received THEN 'sent' ELSE notify_status END,
                notify_error = CASE WHEN :received THEN NULL ELSE notify_error END,
                notify_channel = CASE WHEN :received THEN :channel ELSE notify_channel END,
                notified_at = CASE WHEN :received THEN now() ELSE notified_at END,
                acknowledged_at = CASE WHEN :received THEN now() ELSE acknowledged_at END
            WHERE id = :id AND speaker_prompt_until = :deadline AND speaker_prompt_until > now()
              AND acknowledged_at IS NULL
            RETURNING id
        """), {"id": job_id, "deadline": deadline, "channel": f"speaker_area:{satellite}",
               "received": received}) is not None


async def claim_broadcast(engine: AsyncEngine, job_id: int) -> bool:
    async with engine.begin() as connection:
        return await connection.scalar(text("""
            UPDATE jobs SET speaker_fallback_at = now()
            WHERE id = :id AND speaker_prompt_until <= now() AND acknowledged_at IS NULL
              AND speaker_fallback_at IS NULL
              AND COALESCE(notify_status, 'pending') IN ('pending', 'failed')
            RETURNING id
        """), {"id": job_id}) is not None
