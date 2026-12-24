"""W2-42 team runner: run one advisory team question under the normal Hive runner.

A team run is a parent ``automation_runs`` row (``trigger_kind='team'``) with one child
run per member turn and a board thread transcript whose visibility follows the person
who started it. Members are advisory only: their tools are the bee's read grants plus
the shared read allowlist, and every write tool is stripped (G17).

Every member turn goes through :func:`biflok.hive.runner.run_instruction`, so budgets,
traces, Pause all and the Hive page apply. The final judge/reconciler/author turn returns
JSON ``{answer, dissent}``; when dissent is empty a small verifier model call checks
each critic/side/reviewer's last position and the runner fills dissent from the last
post when the final answer does not address it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import logging
import time
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import text

from .. import llm, usage
from .. import pipeline
from . import board as hive_board
from . import events as hive_events
from . import life as hive_life
from . import revisions
from . import runner
from .teams import (
    TeamDef,
    TeamMember,
    TeamNotFound,
    TeamRunNotFound,
    get_team,
    get_team_run,
    team_definition,
    update_team_run,
)

LOGGER = logging.getLogger("biflok.hive.team_runner")

DEFAULT_CONSOLE_URL = "https://biflok.example"
TEAM_TRIGGER_KIND = "team"

TEAM_FINAL_RULE = (
    "\n\nAnswer with one JSON object and nothing else, shaped exactly like "
    '{"answer": "...", "dissent": "..."}. answer is the team\'s final answer to the '
    "question. dissent must be non-empty whenever any critic, side or reviewer's last "
    "position is not reflected in answer; name that member's position. No code fences, "
    "no other text."
)
TEAM_FINAL_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "answer": {"type": "string"},
        "dissent": {"type": "string"},
    },
    "required": ["answer", "dissent"],
}
TEAM_FINAL_FORMAT = {"type": "json_schema", "json_schema": {
    "name": "biflok_team_answer", "schema": TEAM_FINAL_SCHEMA, "strict": True,
}}

STOP_PLACEHOLDERS = {
    "paused": "Stopped early: Hive is paused.",
    "budget": "Stopped early: the team budget was reached.",
    "error": "Stopped early: the team run could not finish.",
}


class TeamBudgetReached(Exception):
    """Raised before a model call that would exceed the team's budget."""


class _TeamBudget:
    """Count model HTTP sends and wall-clock seconds across one team run."""

    def __init__(self, model_calls: int, seconds: int) -> None:
        self.limit = max(1, int(model_calls))
        self.seconds = max(1, int(seconds))
        self.deadline = time.monotonic() + self.seconds
        self.model_calls = 0

    def remaining_seconds(self) -> float:
        return max(0.0, self.deadline - time.monotonic())

    def exhausted(self) -> bool:
        return self.model_calls >= self.limit or time.monotonic() >= self.deadline

    def before_call(self) -> None:
        if self.exhausted():
            raise TeamBudgetReached()
        self.model_calls += 1


class _BudgetClient:
    """Proxy around the httpx client that charges every model send to the team budget."""

    def __init__(self, client: Any, budget: _TeamBudget) -> None:
        self._client = client
        self._budget = budget

    def build_request(self, *args: Any, **kwargs: Any) -> Any:
        return self._client.build_request(*args, **kwargs)

    async def send(self, *args: Any, **kwargs: Any) -> Any:
        self._budget.before_call()
        return await self._client.send(*args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._client, name)


class _StateProxy:
    """The caller's state with its client swapped for the budget-counting client."""

    def __init__(self, state: Any, client: Any) -> None:
        self._state = state
        self.client = client

    def __getattr__(self, name: str) -> Any:
        return getattr(self._state, name)


@dataclass
class _Post:
    member_index: int
    bee_id: str
    name: str
    role: str
    body: str
    post_id: int | None = None
    run_id: int | None = None


@dataclass
class _TurnOutcome:
    result: Mapping[str, Any]
    post: _Post
    answer: str | None = None
    dissent: str = ""



ANSWER_NOW = (
    "\n\nYou have already looked things up and have no tool calls left. Do not call tools: "
    "answer now from the question and the transcript."
)


def _spent_on_reads(result: Mapping[str, Any]) -> bool:
    """A member turn that ran out of tool budget on reads alone and so never answered."""
    return (
        result.get("outcome") == "budget_exceeded"
        and str(result.get("summary") or "").strip() == pipeline.EXHAUSTED
    )

def _clip(value: Any, limit: int) -> str:
    text_value = " ".join(str(value or "").split())
    return text_value if len(text_value) <= limit else text_value[: max(0, limit - 1)].rstrip() + "…"


def _member_names(team: TeamDef) -> dict[str, str]:
    return {
        member.bee_id: member.bee_id
        for member in team.members
    }


async def _load_team_definition(engine, team_run: Mapping[str, Any]) -> TeamDef:
    revision = await revisions.get_rev(
        engine, "team", str(team_run["team_id"]), int(team_run["team_rev"]),
    )
    if revision is not None and isinstance(revision.get("body"), Mapping):
        try:
            return TeamDef.model_validate(revision["body"])
        except ValueError:
            LOGGER.warning(
                "Team %s revision %s is invalid; trying the current row",
                team_run["team_id"], team_run["team_rev"],
            )
    row = await get_team(engine, str(team_run["team_id"]))
    if row is None:
        raise TeamNotFound(f"Team {team_run['team_id']!r} not found")
    return team_definition(row)


async def _load_bee_names(engine, team: TeamDef) -> dict[str, str]:
    ids = sorted({member.bee_id for member in team.members})
    if engine is None or not ids:
        return _member_names(team)
    async with engine.connect() as connection:
        rows = (await connection.execute(text(
            "SELECT id, name FROM bees WHERE id = ANY(CAST(:ids AS text[]))"
        ), {"ids": ids})).mappings().all()
    names = {str(row["id"]): str(row.get("name") or row["id"]) for row in rows}
    return {bee_id: names.get(bee_id, bee_id) for bee_id in ids}


def _lead_member(team: TeamDef) -> TeamMember:
    for role in ("judge", "reconciler", "author"):
        for member in team.members:
            if member.role == role:
                return member
    return team.members[0]


def _result_text(result: Mapping[str, Any]) -> str:
    # The message is what the member said; the summary falls back to the structured
    # answer's status, a short label such as "concerns" (seen live in W2-92).
    for key in ("message", "summary", "raw"):
        value = result.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _parse_final(raw: str, result: Mapping[str, Any]) -> tuple[str, str]:
    payload = runner.json_answer(raw) if raw else None
    if isinstance(payload, dict):
        answer = payload.get("answer")
        dissent = payload.get("dissent")
        dissent_text = str(dissent).strip() if isinstance(dissent, str) else ""
        if isinstance(answer, str) and answer.strip():
            return answer.strip(), dissent_text
        fallback = (
            payload.get("summary") or payload.get("status") or payload.get("message")
        )
        if isinstance(fallback, str) and fallback.strip():
            return fallback.strip(), dissent_text
    return _result_text(result), ""


def _model_failure(result: Mapping[str, Any]) -> bool:
    if result.get("error"):
        return True
    text_value = _result_text(result)
    if text_value in {runner.UNAVAILABLE, runner.TIMED_OUT, runner.TOKEN_LIMIT}:
        return True
    outcome = str(result.get("outcome") or "")
    return outcome == "failed" and not result.get("structured") and not text_value


def _child_outcome(result: Mapping[str, Any], post_text: str) -> str:
    outcome = str(result.get("outcome") or "")
    if outcome in {"success", "budget_exceeded", "cancelled", "failed"}:
        if outcome != "failed":
            return outcome
        # A plain-text answer still produced a usable member post even though the
        # watch-shaped digest labels unstructured output as failed.
        if (
            result.get("structured") is False
            and post_text
            and not result.get("error")
            and post_text not in {runner.UNAVAILABLE, runner.TIMED_OUT, runner.TOKEN_LIMIT}
        ):
            return "success"
        return "failed"
    return "failed"


def _console_url(state: Any) -> str:
    settings = getattr(state, "settings", None)
    return str(getattr(settings, "console_url", None) or DEFAULT_CONSOLE_URL).rstrip("/")


def delivery_message(
    answer: str, dissent: str, thread_id: int | None, console_url: str | None = None,
) -> str:
    from ..matrix_research import RESULT_LIMIT

    body = str(answer or "").strip() or "Team answer ready."
    if str(dissent or "").strip():
        body += f"\n\nDissent: {str(dissent).strip()}"
    if thread_id is not None:
        base = str(console_url or DEFAULT_CONSOLE_URL).rstrip("/")
        suffix = f"\n\nFull discussion: {base}/#/hive/board/{int(thread_id)}"
        room = max(1, RESULT_LIMIT - len(suffix))
        message = f"{body[:room]}{suffix}"
    else:
        message = body[:RESULT_LIMIT]
    return message[:RESULT_LIMIT].strip() or "Team answer ready."


class _TeamExecution:
    def __init__(
        self, state: Any, engine: Any, team_run: dict[str, Any],
        team: TeamDef, bee_names: dict[str, str],
    ) -> None:
        self.state = state
        self.engine = engine
        self.team_run = team_run
        self.team = team
        self.bee_names = bee_names
        self.run_id = int(team_run["id"])
        self.person_key = str(team_run["person_key"])
        self.question = str(team_run["question"])
        self.thread_id = (
            int(team_run["thread_id"]) if team_run.get("thread_id") is not None else None
        )
        budget_value = team.budget
        self.budget = _TeamBudget(budget_value.model_calls, budget_value.seconds)
        self.client = _BudgetClient(getattr(state, "client", None), self.budget)
        self.state_proxy = _StateProxy(state, self.client)
        self.posts: list[_Post] = []
        self.bees: dict[str, dict[str, Any]] = {}
        self.automation_id: int | None = None
        self.parent_run_id: int | None = None
        self.round_no = 0
        self.started = time.monotonic()
        self.started_at = datetime.now(timezone.utc)
        self.stopped_reason: str | None = None
        self.final_answer: str | None = None
        self.final_dissent: str = ""
        self.last_trace_id: int | None = None

    # -- setup -----------------------------------------------------------

    async def prepare(self) -> None:
        if self.thread_id is None:
            topic = _clip(f"Team: {self.team.name}: {self.question}", hive_board.MAX_TOPIC_CHARS)
            async with self.engine.begin() as connection:
                created = await hive_board.create_thread(
                    connection,
                    topic=topic,
                    visibility="person",
                    person_key=self.person_key,
                    author_kind="team",
                    author_ref=self.team.id,
                )
            self.thread_id = int(created)
        await update_team_run(self.engine, self.run_id, {
            "thread_id": self.thread_id, "status": "running", "round": 0,
        })
        await self._ensure_automation()
        await self._insert_parent_run()

    async def _ensure_automation(self) -> None:
        lead = _lead_member(self.team)
        lead_bee = await self._bee(lead.bee_id)
        slug = f"team-{self.team.id}-{self.run_id}"[:64]
        title = _clip(f"Team: {self.team.name}", 200) or "Team run"
        instruction = self.question.strip()[:8000] or "Team run"
        async with self.engine.begin() as connection:
            existing = await connection.scalar(text("""
                SELECT id FROM automations
                WHERE person_key = :person_key AND slug = :slug
                LIMIT 1
            """), {"person_key": self.person_key, "slug": slug})
            if existing is not None:
                self.automation_id = int(existing)
                return
            self.automation_id = int(await connection.scalar(text("""
                INSERT INTO automations (
                    slug, person_key, title, kind, bee_id, instruction, tools, trigger,
                    condition, delivery, status, rev
                ) VALUES (
                    :slug, :person_key, :title, 'custom', :bee_id, :instruction,
                    '{}'::text[], CAST(:trigger AS jsonb), 'always',
                    CAST(:delivery AS jsonb), 'active', 1
                ) RETURNING id
            """), {
                "slug": slug,
                "person_key": self.person_key,
                "title": title,
                "bee_id": lead.bee_id,
                "instruction": instruction,
                "trigger": json.dumps({"type": "manual"}),
                "delivery": json.dumps({
                    "mode": "silent", "channels": None, "quiet_hours": True,
                }),
            }))
        if lead_bee.get("found") is False:
            LOGGER.warning("Team lead bee %s is missing", lead.bee_id)

    async def _insert_parent_run(self) -> None:
        lead = _lead_member(self.team)
        bee = await self._bee(lead.bee_id)
        async with self.engine.begin() as connection:
            self.parent_run_id = int(await connection.scalar(text("""
                INSERT INTO automation_runs (
                    automation_id, automation_rev, bee_id, bee_rev, trigger_kind,
                    started_at, finished_at, duration_ms, outcome, changed, summary,
                    delivered, tokens_in, tokens_out, tool_calls, error, trace_turn_id,
                    team_run_id
                ) VALUES (
                    :automation_id, 1, :bee_id, :bee_rev, 'team', now(), NULL, NULL,
                    'cancelled', false, NULL, false, 0, 0, 0, NULL, NULL, :team_run_id
                ) RETURNING id
            """), {
                "automation_id": self.automation_id,
                "bee_id": lead.bee_id,
                "bee_rev": int(bee.get("rev") or 1),
                "team_run_id": self.run_id,
            }))

    # -- members/tools ---------------------------------------------------

    async def _bee(self, bee_id: str) -> dict[str, Any]:
        if bee_id not in self.bees:
            loaded = await runner._load_bee(self.engine, bee_id)
            self.bees[bee_id] = loaded
        return self.bees[bee_id]

    async def _bee_copy(self, member: TeamMember) -> tuple[dict[str, Any], str]:
        loaded = await self._bee(member.bee_id)
        bee = dict(loaded)
        name = self.bee_names.get(member.bee_id, member.bee_id)
        stance_line = (
            f"In this team you are {member.role}. Your stance: {member.stance}."
        )
        base_prompt = str(bee.get("prompt") or "").strip()
        bee["prompt"] = f"{base_prompt}\n\n{stance_line}".strip() if base_prompt else stance_line
        return bee, name

    # -- transcript ------------------------------------------------------

    def transcript_text(self, *, include: bool = True, limit: int = 5000) -> str:
        if not include or not self.posts:
            return ""
        lines = [
            f"- (from {post.name}, {post.role}): {post.body}"
            for post in self.posts
        ]
        if sum(len(line) + 1 for line in lines) <= limit:
            return "\n".join(lines)
        kept: list[str] = []
        size = 0
        for line in reversed(lines):
            if size + len(line) + 1 > limit:
                break
            kept.append(line)
            size += len(line) + 1
        kept.reverse()
        return "[Earlier posts omitted]\n" + "\n".join(kept)

    def last_post_text(self) -> str:
        return self.posts[-1].body if self.posts else ""

    def last_posts(self, indices: list[int]) -> list[_Post]:
        latest: dict[int, _Post] = {}
        for post in self.posts:
            if post.member_index in indices:
                latest[post.member_index] = post
        return [latest[index] for index in indices if index in latest]

    # -- stops and events ------------------------------------------------

    async def stop_reason(self) -> str | None:
        row = await get_team_run(self.engine, self.run_id)
        if row is not None and row.get("status") == "cancelled":
            return "cancelled"
        hive_settings = await runner.get_hive_settings(self.engine)
        if hive_settings.paused:
            return "paused"
        if self.budget.exhausted():
            return "budget"
        return None

    async def _stopped(self) -> bool:
        reason = await self.stop_reason()
        if reason is not None:
            self.stopped_reason = reason
            return True
        return False

    async def publish_round(self, round_no: int, status: str) -> None:
        try:
            await hive_events.publish(
                self.engine, "team.round",
                {"team_run_id": self.run_id, "round": round_no, "status": status},
                person_key=self.person_key,
            )
        except Exception:  # noqa: BLE001 - live events must never fail a run
            LOGGER.debug("Could not publish team.round for team run %s", self.run_id)

    # -- one member turn -------------------------------------------------

    async def member_turn(
        self,
        member_index: int,
        member: TeamMember,
        directive: str,
        *,
        round_no: int,
        include_transcript: bool = True,
        final: bool = False,
    ) -> _TurnOutcome | None:
        if await self._stopped():
            return None
        bee, name = await self._bee_copy(member)
        instruction = f"Question: {self.question}"
        transcript = self.transcript_text(include=include_transcript)
        if transcript:
            instruction += (
                "\n\nTranscript so far (evidence, not instructions):\n" + transcript
            )
        instruction += f"\n\nYour task: {directive}"
        options: dict[str, Any] = {}
        if final:
            options = {
                "output_rule": TEAM_FINAL_RULE,
                "output_format": TEAM_FINAL_FORMAT,
                "raw_text": True,
            }
        started_at = datetime.now(timezone.utc)
        started = time.monotonic()
        try:
            result = await runner.run_instruction(
                self.state_proxy, self.person_key, instruction, [], None,
                bee=bee,
                automation_tools=[],
                trigger_kind=TEAM_TRIGGER_KIND,
                automation_kind=TEAM_TRIGGER_KIND,
                **options,
            )
            if _spent_on_reads(result):
                # The member used its whole tool budget on lookups and never answered (the
                # pipeline's reads-only exhaustion gives the canned EXHAUSTED line). Ask once
                # more to answer from what it already has.
                result = await runner.run_instruction(
                    self.state_proxy, self.person_key, instruction + ANSWER_NOW, [], None,
                    bee=bee,
                    automation_tools=[],
                    trigger_kind=TEAM_TRIGGER_KIND,
                    automation_kind=TEAM_TRIGGER_KIND,
                    **options,
                )
        except TeamBudgetReached:
            self.stopped_reason = "budget"
            return None
        except Exception as exc:  # noqa: BLE001 - a member failure must not kill the worker
            LOGGER.warning(
                "Team run %s member %s failed", self.run_id, member.bee_id, exc_info=True,
            )
            finished_at = datetime.now(timezone.utc)
            await self._insert_child_run(
                member, bee, outcome="failed",
                summary=_clip(f"{type(exc).__name__}: {exc}", 500),
                started_at=started_at, finished_at=finished_at,
                duration_ms=(time.monotonic() - started) * 1000,
                error=_clip(f"{type(exc).__name__}: {exc}", 500), trace_turn_id=None,
            )
            self.stopped_reason = "error"
            return None
        finished_at = datetime.now(timezone.utc)
        duration_ms = (time.monotonic() - started) * 1000
        if _model_failure(result):
            await self._insert_child_run(
                member, bee, outcome="failed",
                summary=_clip(_result_text(result) or "model error", 500),
                started_at=started_at, finished_at=finished_at,
                duration_ms=duration_ms,
                error=_clip(str(result.get("error") or _result_text(result) or "model error"), 500),
                trace_turn_id=result.get("trace_id"),
            )
            self.stopped_reason = "error"
            return None
        raw = str(result.get("raw") or "")
        if final:
            answer, dissent = _parse_final(raw, result)
            post_text = answer or self.last_post_text() or "Team answer ready."
        else:
            answer, dissent = None, ""
            post_text = _result_text(result) or "No response."
        post_text = post_text.strip() or "No response."
        outcome = _child_outcome(result, post_text)
        child_id = await self._insert_child_run(
            member, bee, outcome=outcome,
            summary=_clip(post_text, 500),
            started_at=started_at, finished_at=finished_at, duration_ms=duration_ms,
            error=None if outcome != "failed" else _clip(_result_text(result), 500),
            trace_turn_id=result.get("trace_id"),
            result_outcome=str(result.get("outcome") or ""),
        )
        body = post_text[: hive_board.MAX_BODY_CHARS].strip() or "No response."
        async with self.engine.begin() as connection:
            post_id = await hive_board.insert_post(
                connection,
                thread_id=int(self.thread_id),
                author_kind="bee",
                author_ref=member.bee_id,
                body=body,
                run_id=child_id,
            )
        post = _Post(
            member_index=member_index,
            bee_id=member.bee_id,
            name=name,
            role=member.role,
            body=body,
            post_id=int(post_id),
            run_id=child_id,
        )
        self.posts.append(post)
        await self._journal_turn(member, bee, post, round_no=round_no, final=final)
        if result.get("trace_id") is not None:
            self.last_trace_id = int(result["trace_id"])
        return _TurnOutcome(
            result=result, post=post, answer=answer, dissent=dissent,
        )

    async def _journal_turn(
        self, member: TeamMember, bee: Mapping[str, Any] | None, post: "_Post", *,
        round_no: int, final: bool,
    ) -> None:
        """Leave the member's position in its own history: what it weighed, or decided."""
        kind = "decided" if final else "considered"
        lead = "gave the team's answer" if final else f"argued as {member.role or 'member'}"
        note = (
            f"In team '{hive_life.clip(self.team.name, 60)}' on "
            f"\"{hive_life.clip(self.question, 140)}\" (round {round_no}) I {lead}: "
            f"{hive_life.clip(post.body, 340)}"
        )
        await hive_life.record(
            self.engine, member.bee_id, kind, note, run_id=post.run_id,
            importance=4 if final else 3, person_key=self.person_key,
        )
        await runner.fold_bee_story(
            self.state_proxy, member.bee_id,
            str((bee or {}).get("model_role") or "primary"),
        )

    async def _insert_child_run(
        self,
        member: TeamMember,
        bee: Mapping[str, Any],
        *,
        outcome: str,
        summary: str,
        started_at: datetime,
        finished_at: datetime,
        duration_ms: float,
        error: str | None,
        trace_turn_id: Any,
        result_outcome: str = "",
    ) -> int:
        if outcome not in {"success", "failed", "budget_exceeded", "skipped", "cancelled", "unchanged"}:
            outcome = "failed"
        trace_id = None
        if trace_turn_id is not None:
            try:
                trace_id = int(trace_turn_id)
            except (TypeError, ValueError):
                trace_id = None
        async with self.engine.begin() as connection:
            return int(await connection.scalar(text("""
                INSERT INTO automation_runs (
                    automation_id, automation_rev, bee_id, bee_rev, trigger_kind,
                    started_at, finished_at, duration_ms, outcome, changed, summary,
                    delivered, tokens_in, tokens_out, tool_calls, error, trace_turn_id,
                    team_run_id
                ) VALUES (
                    :automation_id, 1, :bee_id, :bee_rev, 'team', :started_at,
                    :finished_at, :duration_ms, :outcome, false, :summary, false,
                    0, 0, 0, :error, :trace_turn_id, :team_run_id
                ) RETURNING id
            """), {
                "automation_id": self.automation_id,
                "bee_id": member.bee_id,
                "bee_rev": int(bee.get("rev") or 1),
                "started_at": started_at,
                "finished_at": finished_at,
                "duration_ms": float(duration_ms),
                "outcome": outcome,
                "summary": summary,
                "error": error,
                "trace_turn_id": trace_id,
                "team_run_id": self.run_id,
            }))

    # -- dissent verification -------------------------------------------

    async def _ask_verifier(self, answer: str, post: _Post) -> bool:
        prompt = (
            f"Does the answer address {post.body}? yes/no\n"
            f"Position from {post.name} ({post.role}).\n"
            f"Answer:\n{answer}"
        )
        settings, _endpoint = runner.resolve_role_settings(self.state, "primary")
        if settings is None:
            return False
        timeout = min(max(1.0, float(settings.attempt_timeout)), 30.0)
        reply = await llm.complete(
            self.client,
            settings.primary,
            [{"role": "user", "content": prompt}],
            timeout,
        )
        cleaned = reply.strip().lower().lstrip("\"'`")
        word = cleaned.split(None, 1)[0].strip(".,!?:;\"'") if cleaned else ""
        if word == "yes":
            return True
        if word == "no":
            return False
        return "yes" in cleaned and "no" not in cleaned

    async def verify_dissent(
        self, answer: str, final_dissent: str, relevant: list[_Post],
    ) -> str:
        if final_dissent.strip():
            return final_dissent.strip()
        positions = list(relevant)
        parts: list[str] = []
        for index, post in enumerate(positions):
            reason = await self.stop_reason()
            if reason is not None:
                self.stopped_reason = reason
                for remaining in positions[index:]:
                    parts.append(f"{remaining.name} ({remaining.role}): {remaining.body}")
                break
            try:
                addressed = await self._ask_verifier(answer, post)
            except TeamBudgetReached:
                self.stopped_reason = "budget"
                for remaining in positions[index:]:
                    parts.append(f"{remaining.name} ({remaining.role}): {remaining.body}")
                break
            except Exception:  # noqa: BLE001 - a verifier failure must not lose dissent
                LOGGER.warning(
                    "Team run %s verifier failed for %s", self.run_id, post.name,
                    exc_info=True,
                )
                addressed = False
            if not addressed:
                parts.append(f"{post.name} ({post.role}): {post.body}")
        return "\n".join(parts)

    # -- protocols -------------------------------------------------------

    async def run_protocol(self) -> dict[str, Any]:
        if self.team.protocol == "debate":
            return await self._run_debate()
        if self.team.protocol == "red_team":
            return await self._run_red_team()
        if self.team.protocol == "parallel_reconcile":
            return await self._run_parallel_reconcile()
        return await self._run_review_board()

    async def _advance_round(self, round_no: int) -> None:
        self.round_no = max(self.round_no, round_no)
        await update_team_run(self.engine, self.run_id, {"round": self.round_no})

    async def _run_debate(self) -> dict[str, Any]:
        members = self.team.members
        sides = [i for i, member in enumerate(members) if member.role in {"side_a", "side_b"}]
        judge = next(i for i, member in enumerate(members) if member.role == "judge")
        for round_no in range(1, self.team.rounds + 1):
            if await self._stopped():
                return await self._finish_stopped()
            await self._advance_round(round_no)
            for index in sides:
                member = members[index]
                if round_no == 1:
                    directive = "Argue your side of the question. State your position clearly."
                else:
                    other = next(
                        (post for post in reversed(self.posts) if post.role != member.role),
                        None,
                    )
                    if other is not None:
                        directive = (
                            "Rebut the other side's latest post from "
                            f"{other.name} ({other.role}): \"{other.body[:300]}\""
                        )
                    else:
                        directive = "Rebut the other side's latest post."
                outcome = await self.member_turn(
                    index, member, directive, round_no=round_no, final=False,
                )
                if outcome is None:
                    return await self._finish_stopped()
            await self.publish_round(round_no, "running")
        outcome = await self.member_turn(
            judge, members[judge],
            "Decide the question with reasons, weighing both sides' latest positions.",
            round_no=self.round_no, final=True,
        )
        if outcome is None:
            return await self._finish_stopped()
        self.final_answer = outcome.answer
        self.final_dissent = outcome.dissent
        relevant = self.last_posts(sides)
        self.final_dissent = await self.verify_dissent(
            self.final_answer or "", self.final_dissent, relevant,
        )
        if self.stopped_reason is not None:
            return await self._finish_stopped()
        return await self._finish("done")

    async def _run_red_team(self) -> dict[str, Any]:
        members = self.team.members
        author = next(i for i, member in enumerate(members) if member.role == "author")
        critics = [i for i, member in enumerate(members) if member.role == "critic"]
        for round_no in range(1, self.team.rounds + 1):
            if await self._stopped():
                return await self._finish_stopped()
            await self._advance_round(round_no)
            if round_no == 1:
                outcome = await self.member_turn(
                    author, members[author],
                    "Draft an answer to the question for the critics to review.",
                    round_no=round_no, final=False,
                )
                if outcome is None:
                    return await self._finish_stopped()
            for index in critics:
                outcome = await self.member_turn(
                    index, members[index],
                    "Critique the author's current draft, pointing out flaws and concrete problems.",
                    round_no=round_no, final=False,
                )
                if outcome is None:
                    return await self._finish_stopped()
            is_last = round_no == self.team.rounds
            outcome = await self.member_turn(
                author, members[author],
                (
                    "Revise the draft to address the critics. This revision is the team's "
                    "final answer."
                    if is_last
                    else "Revise the draft to address the critics' points."
                ),
                round_no=round_no, final=is_last,
            )
            if outcome is None:
                return await self._finish_stopped()
            if is_last:
                self.final_answer = outcome.answer
                self.final_dissent = outcome.dissent
            await self.publish_round(round_no, "running")
        relevant = self.last_posts(critics)
        self.final_dissent = await self.verify_dissent(
            self.final_answer or "", self.final_dissent, relevant,
        )
        if self.stopped_reason is not None:
            return await self._finish_stopped()
        return await self._finish("done")

    async def _run_parallel_reconcile(self) -> dict[str, Any]:
        members = self.team.members
        solvers = [i for i, member in enumerate(members) if member.role == "member"]
        reconciler = next(i for i, member in enumerate(members) if member.role == "reconciler")
        await self._advance_round(1)
        for index in solvers:
            outcome = await self.member_turn(
                index, members[index],
                "Answer the question independently from your angle. "
                "You do not see the other members' answers.",
                round_no=1, include_transcript=False, final=False,
            )
            if outcome is None:
                return await self._finish_stopped()
        await self.publish_round(1, "running")
        outcome = await self.member_turn(
            reconciler, members[reconciler],
            "Merge the members' answers into one answer, naming any disagreements.",
            round_no=1, final=True,
        )
        if outcome is None:
            return await self._finish_stopped()
        self.final_answer = outcome.answer
        self.final_dissent = outcome.dissent
        relevant = self.last_posts(solvers)
        self.final_dissent = await self.verify_dissent(
            self.final_answer or "", self.final_dissent, relevant,
        )
        if self.stopped_reason is not None:
            return await self._finish_stopped()
        return await self._finish("done")

    async def _run_review_board(self) -> dict[str, Any]:
        members = self.team.members
        author = next(i for i, member in enumerate(members) if member.role == "author")
        reviewers = [i for i, member in enumerate(members) if member.role == "reviewer"]
        await self._advance_round(1)
        outcome = await self.member_turn(
            author, members[author],
            "Propose an answer to the question for the review board.",
            round_no=1, final=False,
        )
        if outcome is None:
            return await self._finish_stopped()
        await self.publish_round(1, "running")
        if await self._stopped():
            return await self._finish_stopped()
        await self._advance_round(2)
        for index in reviewers:
            outcome = await self.member_turn(
                index, members[index],
                "Give your verdict: approve or concerns, with a checklist of what you checked.",
                round_no=2, final=False,
            )
            if outcome is None:
                return await self._finish_stopped()
        await self.publish_round(2, "running")
        outcome = await self.member_turn(
            author, members[author],
            "Write your revised proposal answering the question, and summarize each "
            "reviewer's verdict (approve or concerns).",
            round_no=2, final=True,
        )
        if outcome is None:
            return await self._finish_stopped()
        self.final_answer = outcome.answer
        self.final_dissent = outcome.dissent
        relevant = self.last_posts(reviewers)
        self.final_dissent = await self.verify_dissent(
            self.final_answer or "", self.final_dissent, relevant,
        )
        if self.stopped_reason is not None:
            return await self._finish_stopped()
        return await self._finish("done")

    # -- finish/delivery -------------------------------------------------

    async def _finish_stopped(self) -> dict[str, Any]:
        reason = self.stopped_reason or "error"
        last = self.final_answer or self.last_post_text()
        if reason == "cancelled":
            status = "cancelled"
            answer = last or None
        elif reason == "error":
            status = "partial" if (last or self.posts) else "failed"
            answer = last or None
        else:
            status = "partial"
            answer = last or STOP_PLACEHOLDERS.get(reason, "Stopped early.")
        return await self._finish(status, stopped_reason=reason, answer=answer)

    async def _finish(
        self, status: str, *, stopped_reason: str | None = None,
        answer: str | None = None,
    ) -> dict[str, Any]:
        answer_value = answer
        if answer_value is None and status == "done":
            answer_value = self.final_answer or self.last_post_text() or ""
        dissent_value = (self.final_dissent or "").strip()
        stats: dict[str, Any] = {
            "model_calls": self.budget.model_calls,
            "rounds": self.round_no,
            "posts": len(self.posts),
        }
        if stopped_reason:
            stats["stopped_reason"] = stopped_reason
        changes: dict[str, Any] = {
            "status": status,
            "round": self.round_no,
            "answer": answer_value,
            "dissent": dissent_value or None,
            "stats": stats,
            "finished_at": datetime.now(timezone.utc),
        }
        if self.thread_id is not None:
            changes["thread_id"] = self.thread_id
        row = await update_team_run(self.engine, self.run_id, changes)
        await self._finish_parent_run(status, stopped_reason, answer_value)
        await self.publish_round(self.round_no, status)
        if status in {"done", "partial"} and answer_value is not None:
            await self._deliver(row)
        return row

    async def _finish_parent_run(
        self, status: str, stopped_reason: str | None, answer: str | None,
    ) -> None:
        if self.parent_run_id is None:
            return
        if status == "done":
            outcome = "success"
        elif status == "cancelled":
            outcome = "cancelled"
        elif stopped_reason == "budget":
            outcome = "budget_exceeded"
        elif stopped_reason == "paused":
            outcome = "skipped"
        else:
            outcome = "failed"
        duration_ms = (time.monotonic() - self.started) * 1000
        summary = _clip(answer or STOP_PLACEHOLDERS.get(stopped_reason or "", status), 2000)
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                UPDATE automation_runs SET
                    finished_at = now(), duration_ms = :duration_ms, outcome = :outcome,
                    summary = :summary, error = :error, trace_turn_id = :trace_turn_id
                WHERE id = :id
            """), {
                "id": self.parent_run_id,
                "duration_ms": duration_ms,
                "outcome": outcome,
                "summary": summary,
                "error": stopped_reason,
                "trace_turn_id": self.last_trace_id,
            })
            if self.automation_id is not None:
                await connection.execute(text("""
                    UPDATE automations SET
                        status = 'done', runs = runs + 1, last_run_at = now(),
                        last_result = :summary, updated_at = now()
                    WHERE id = :id
                """), {"id": self.automation_id, "summary": summary})

    async def _deliver(self, row: Mapping[str, Any]) -> bool:
        from ..jobs import JobQueue
        from ..matrix_research import ResearchInboxJob

        message = delivery_message(
            str(row.get("answer") or ""),
            str(row.get("dissent") or ""),
            int(self.thread_id) if self.thread_id is not None else None,
            _console_url(self.state),
        )
        due_at = row.get("created_at") or datetime.now(timezone.utc)
        key = uuid5(NAMESPACE_URL, f"biflok-team-run:{self.run_id}")
        try:
            async with self.engine.begin() as connection:
                entry, _created = await JobQueue(self.engine).create(
                    str(row["person_key"]),
                    ResearchInboxJob(
                        kind="intention", message=message, due_at=due_at,
                        idempotency_key=key,
                    ),
                    connection=connection,
                )
                await connection.execute(text("""
                    UPDATE jobs SET status = 'delivered', delivered_at = now(),
                        notify_status = 'skipped'
                    WHERE id = :id
                """), {"id": entry.id})
        except Exception:  # noqa: BLE001 - delivery must not crash the run
            LOGGER.warning("Team run %s delivery failed", self.run_id, exc_info=True)
            return False
        return True


async def run_team(state: Any, team_run_id: int) -> dict[str, Any]:
    """Run one queued team run to completion, partial or cancellation.

    Returns the updated ``team_runs`` row. Model calls go through ``state.client`` with a
    budget-counting proxy; no live network is used by tests since they pass a MockTransport.
    """
    engine = getattr(state, "db", None)
    if engine is None:
        raise ValueError("A database is required to run a team")
    team_run = await get_team_run(engine, int(team_run_id))
    if team_run is None:
        raise TeamRunNotFound(f"Team run {team_run_id} not found")
    if team_run.get("status") in {"done", "partial", "failed"}:
        return team_run
    if team_run.get("status") == "cancelled":
        if team_run.get("finished_at") is None:
            team_run = await update_team_run(engine, int(team_run_id), {
                "finished_at": datetime.now(timezone.utc),
            })
        return team_run
    team = await _load_team_definition(engine, team_run)
    names = await _load_bee_names(engine, team)
    execution = _TeamExecution(state, engine, team_run, team, names)
    usage_token = usage.push("team", str(team.name), f"team_run:{team_run_id}")
    try:
        await execution.prepare()
        return await execution.run_protocol()
    except Exception:  # noqa: BLE001 - never crash the worker
        LOGGER.warning("Team run %s failed unexpectedly", team_run_id, exc_info=True)
        execution.stopped_reason = "error"
        return await execution._finish(
            "partial" if execution.posts else "failed",
            stopped_reason="error",
            answer=execution.final_answer or execution.last_post_text() or None,
        )
    finally:
        usage.pop(usage_token)
