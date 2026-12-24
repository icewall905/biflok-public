"""The HealthHub agent API client core (HB-06a).

``HealthHubClient`` is the typed async client for HealthHub's ``/api/agent/v1/*``
routes (01 §1.2, 02 §2.2); HB-06b/HB-06c add one method per route on top of
:meth:`HealthHubClient.request`. The base URL is the account's saved URL and HTTPS is
required except towards an RFC1918 address, the same rule ``biflok.accounts`` enforces
when the account is saved (HB-04). Errors become :class:`HealthHubError` with a closed
``kind`` set mapped from the status (401/403/404/409/422/429/503) and, for a 403, the
body's own code (``forbidden_person`` vs ``missing_scope``).

The token rides in the ``Authorization`` header only: it is never logged, never put in
an error message, and upstream text that echoes it is redacted (07 §7.4). Bodies are
never logged (07 §7.6); the debug line names the method, the code-owned path and the
status only. Writes carry an ``Idempotency-Key`` (02 §2.2, at most 80 characters).
:func:`compact` shrinks a tool result the way 06 §6.1 specifies: nulls dropped, floats
rounded to 1 dp, the known lists capped, and the JSON kept within 12 000 characters.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import date
from typing import Any, Literal
from urllib.parse import quote, urlsplit
from uuid import uuid4

import httpx

from ..accounts import TIMEOUT, checked_url, https_required
from .models import INSIGHT_TABS

logger = logging.getLogger(__name__)

API_PREFIX = "/api/agent/v1"
MAX_IDEMPOTENCY_KEY = 80  # 02 §2.2
MAX_ERROR_MESSAGE = 300
MAX_RESULT_CHARS = 12_000  # 06 §6.1: one tool result stays within this many characters
LIST_CAPS = {"entries": 40, "days": 31, "workouts": 30}  # 06 §6.1
REDACTED = "[redacted]"

ErrorKind = Literal[
    "unauthorized", "forbidden", "forbidden_person", "missing_scope", "not_found",
    "conflict", "invalid", "rate_limited", "unavailable", "unknown",
]
# The statuses HB-06a maps; anything else is "unknown". A 403 names its own code.
KIND_BY_STATUS: dict[int, ErrorKind] = {
    400: "invalid", 401: "unauthorized", 403: "forbidden", 404: "not_found",
    409: "conflict", 422: "invalid", 429: "rate_limited", 503: "unavailable",
}
NOT_APPLICABLE = "not_applicable"  # a 403 code: the data does not exist for this person
FORBIDDEN_KINDS: dict[str, ErrorKind] = {
    "forbidden_person": "forbidden_person", "missing_scope": "missing_scope",
}
# Written here, never taken from upstream, when the answer names no message.
FALLBACK_MESSAGE: dict[str, str] = {
    "unauthorized": "HealthHub rejected the token.",
    "forbidden": "HealthHub refused the request.",
    "forbidden_person": "HealthHub refused: this token may not act for that person.",
    "missing_scope": "HealthHub refused: the token lacks the required scope.",
    "not_found": "HealthHub has no such item.",
    "conflict": "HealthHub reported a conflict.",
    "invalid": "HealthHub rejected the request as invalid.",
    "rate_limited": "HealthHub asked to slow down.",
    "unavailable": "HealthHub is unavailable.",
    "unknown": "HealthHub answered unexpectedly.",
}

# --- Path-segment validators (07 §7.3) ---------------------------------------------------------
# Untrusted text never reaches a URL: a path segment is an int, a strict ISO date, a
# member of a closed set, or percent-encoded free text. Query values and JSON bodies
# ride httpx's own encoding and need no validation here.

_DAY_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
MEAL_PLAN_MEALS = ("breakfast", "lunch", "snack")  # 02 §2.4: dinner is refused, use dinners
MEALS = ("breakfast", "lunch", "dinner", "snack")
REPORT_KINDS = ("morning", "evening", "weekly", "nudge")
DECISIONS = ("accept", "decline")
MAX_SEGMENT = 200


def _day(value: str) -> str:
    """A ``{date}`` path segment: strict ISO YYYY-MM-DD and a real calendar day."""
    if not isinstance(value, str) or not _DAY_RE.fullmatch(value):
        raise ValueError("A date path segment must be YYYY-MM-DD")
    date.fromisoformat(value)
    return value


def _id(value: int) -> int:
    """An ``{id}`` path segment: a positive integer (bools refused)."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError("An id path segment must be a positive integer")
    return value


def _choice(value: str, allowed: tuple[str, ...], what: str) -> str:
    """A closed-set path segment (a meal, an insight tab)."""
    if value not in allowed:
        raise ValueError(f"{what} must be one of: {', '.join(allowed)}")
    return value


def _segment(value: str) -> str:
    """A free-text path segment (a food name, a memory key), percent-encoded."""
    if not isinstance(value, str) or not value or len(value) > MAX_SEGMENT:
        raise ValueError(f"A path segment must be 1-{MAX_SEGMENT} characters")
    return quote(value, safe="")


def _clean(fields: dict[str, Any] | None = None, **extra: Any) -> dict[str, Any]:
    """A query or body map with the unset (None) fields dropped.

    Dropping None is also the amend semantics of 02 §2.4: NULL leaves a field alone.
    """
    merged = {**(fields or {}), **extra}
    return {name: value for name, value in merged.items() if value is not None}


class HealthHubError(Exception):
    """One failed HealthHub call: ``kind``, ``status``, ``message``, ``code`` (01 §1.2).

    Upstream text (the message and the code) is redacted and capped before it is
    stored, so neither ``str(error)`` nor ``error.code`` ever carries the
    Authorization value (07 §7.4). ``status`` 0 means no answer came back at all
    (timeout or transport failure).
    """

    def __init__(self, kind: ErrorKind, status: int, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.status = status
        self.message = message
        self.code = code

    def __str__(self) -> str:
        where = f"HTTP {self.status}" if self.status else "no answer"
        return f"HealthHub {self.kind} ({where}): {self.message}"


class HealthHubClient:
    """One person's HealthHub agent API connection (base URL + bearer token).

    Use it as an async context manager or call :meth:`aclose`. The transport is
    injectable so tests answer through ``httpx.MockTransport``; no real network is
    involved in the build (07 §7.7).
    """

    def __init__(
        self, base_url: str, token: str, *,
        transport: httpx.AsyncBaseTransport | None = None, timeout: httpx.Timeout = TIMEOUT,
    ) -> None:
        url = checked_url(base_url)
        endpoint = urlsplit(url)
        if endpoint.query or endpoint.fragment:
            raise ValueError("Use the HealthHub endpoint without a query or fragment.")
        if https_required(url):
            raise ValueError("Use an HTTPS URL, except towards a private RFC1918 address.")
        if not isinstance(token, str) or not token.strip():
            raise ValueError("A HealthHub token is required")
        self.base_url = url.rstrip("/")
        self._token = token
        self._http = httpx.AsyncClient(
            transport=transport, timeout=timeout, trust_env=False, follow_redirects=False,
        )

    async def __aenter__(self) -> HealthHubClient:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()

    def _url(self, path: str) -> str:
        # Paths are code constants with validated parameters (07 §7.3): untrusted text
        # never reaches a URL through string interpolation here or anywhere else.
        if not path.startswith("/") or "://" in path or ".." in path.split("/"):
            raise ValueError("A HealthHub path must be an absolute path without '..'")
        return self.base_url + API_PREFIX + path

    def _redact(self, text: str) -> str:
        """Upstream text with the token removed and the length bounded (07 §7.4)."""
        cleaned = text.replace(f"Bearer {self._token}", REDACTED).replace(self._token, REDACTED)
        return cleaned if len(cleaned) <= MAX_ERROR_MESSAGE else cleaned[:MAX_ERROR_MESSAGE]

    async def request(
        self, method: str, path: str, *, params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """One call: a 2xx answers its JSON object, anything else raises HealthHubError.

        Query values go through httpx's own encoding, never a format string. Every
        non-GET carries an ``Idempotency-Key`` — the caller's own when given (a routine
        slot, say), a fresh random one otherwise.
        """
        method = method.upper()
        headers = {"Authorization": f"Bearer {self._token}", "Accept": "application/json"}
        if method != "GET":
            key = idempotency_key if idempotency_key is not None else uuid4().hex
            if not key or len(key) > MAX_IDEMPOTENCY_KEY:
                raise ValueError(f"An Idempotency-Key must be 1-{MAX_IDEMPOTENCY_KEY} characters")
            headers["Idempotency-Key"] = key
        try:
            response = await self._http.request(
                method, self._url(path), params=params, json=body, headers=headers,
            )
        except httpx.TimeoutException:
            raise HealthHubError("unavailable", 0, "HealthHub did not answer in time.") from None
        except (httpx.HTTPError, UnicodeError):
            raise HealthHubError("unavailable", 0, "Could not reach HealthHub.") from None
        logger.debug("HealthHub %s %s answered %s", method, path, response.status_code)
        if not 200 <= response.status_code < 300:
            error = self._error(response)
            # "Not applicable" is an answer about the person (someone without a cycle
            # tracker, say), not a fault, so it is not a warning.
            logger.log(
                logging.DEBUG if error.code == NOT_APPLICABLE else logging.WARNING,
                "HealthHub %s %s failed: %s (HTTP %s)", method, path, error.kind, error.status,
            )
            raise error
        return self._payload(response)

    def _error(self, response: httpx.Response) -> HealthHubError:
        """Map an error answer to its kind; upstream text is redacted, never trusted."""
        code: str | None = None
        message: str | None = None
        try:
            payload: Any = response.json()
        except ValueError:
            payload = None
        if isinstance(payload, dict):
            detail = payload.get("error")
            if isinstance(detail, dict):
                raw_code = detail.get("code")
                if isinstance(raw_code, str):
                    code = self._redact(raw_code)
                raw_message = detail.get("message")
                if isinstance(raw_message, str) and raw_message.strip():
                    message = raw_message
        kind = KIND_BY_STATUS.get(response.status_code, "unknown")
        if kind == "forbidden" and code is not None and code in FORBIDDEN_KINDS:
            kind = FORBIDDEN_KINDS[code]
        text = self._redact(message) if message else FALLBACK_MESSAGE[kind]
        return HealthHubError(kind, response.status_code, text, code=code)

    def _payload(self, response: httpx.Response) -> dict[str, Any]:
        """A 2xx body as one JSON object — 02 §2.2 answers are objects, never arrays."""
        if not response.content:
            return {}
        try:
            payload = response.json()
        except ValueError:
            raise HealthHubError(
                "unknown", response.status_code, "HealthHub answered with something that is not JSON.",
            ) from None
        if not isinstance(payload, dict):
            raise HealthHubError(
                "unknown", response.status_code, "HealthHub answered with a JSON value that is not an object.",
            )
        return payload

    # --- 02 §2.3: identity, people, context ---------------------------------------------------
    # Every route takes the optional ``person`` (02 §2.2) as a query parameter; writes
    # also take an ``idempotency_key`` the caller may pin to a routine slot.

    async def me(self) -> dict[str, Any]:
        """GET /me (02 §2.3): the token's subject, display name, can_act_for, scopes."""
        return await self.request("GET", "/me")

    async def people(self) -> dict[str, Any]:
        """GET /people (02 §2.3): subject + can_act_for, each with role self|partner."""
        return await self.request("GET", "/people")

    async def context(
        self, person: str | None = None, day: str | None = None, sections: list[str] | None = None,
    ) -> dict[str, Any]:
        """GET /context (02 §2.3): the context blocks; ``sections`` filters as a csv."""
        params = _clean(person=person, date=day, sections=",".join(sections) if sections else None)
        return await self.request("GET", "/context", params=params)

    async def get_profile(self, person: str | None = None) -> dict[str, Any]:
        """GET /profile (02 §2.3): the settings object plus ``onboarded_at``."""
        return await self.request("GET", "/profile", params=_clean(person=person))

    async def set_profile(
        self, fields: dict[str, Any], person: str | None = None, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """PATCH /profile (02 §2.3): any diet_save_settings key plus ``mark_onboarded``.
        Sent keys are passed as given so an explicit null clears a field (HH-08d)."""
        return await self.request("PATCH", "/profile", params=_clean(person=person),
                                  body=dict(fields), idempotency_key=idempotency_key)

    # --- 02 §2.4: weight and food --------------------------------------------------------------

    async def log_weight(
        self, day: str, weight_kg: float, source: str = "agent",
        person: str | None = None, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """POST /weight (02 §2.4 log_weight): upsert per (person, date); 25-300 kg server-side."""
        body = _clean(date=day, weight_kg=weight_kg, source=source)
        return await self.request("POST", "/weight", params=_clean(person=person), body=body,
                                  idempotency_key=idempotency_key)

    async def get_weight_trend(self, days: int = 28, person: str | None = None) -> dict[str, Any]:
        """GET /weight/trend (02 §2.4 get_weight_trend), clamped to the first weigh-in."""
        return await self.request("GET", "/weight/trend", params=_clean(person=person, days=days))

    async def log_food(
        self, day: str, meal: str, items: str | None = None, time: str | None = None,
        kcal: float | None = None, protein_g: float | None = None, carbs_g: float | None = None,
        fat_g: float | None = None, fiber_g: float | None = None, med_score: float | None = None,
        source: str | None = None, notes: str | None = None,
        components: list[dict[str, Any]] | None = None, force_new: bool | None = None,
        photo_confidence: float | None = None, person: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """POST /food-log (02 §2.4 log_food): answers {entry_id, merged_into?, unresolved[]}."""
        body = _clean(date=day, time=time, meal=meal, items=items, kcal=kcal, protein_g=protein_g,
                      carbs_g=carbs_g, fat_g=fat_g, fiber_g=fiber_g, med_score=med_score,
                      source=source, notes=notes, components=components, force_new=force_new,
                      photo_confidence=photo_confidence)
        return await self.request("POST", "/food-log", params=_clean(person=person), body=body,
                                  idempotency_key=idempotency_key)

    async def amend_food_log(
        self, entry_id: int, fields: dict[str, Any], person: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """PATCH /food-log/{id} (02 §2.4 amend_food_log): any log_food field, plus ``date``."""
        return await self.request("PATCH", f"/food-log/{_id(entry_id)}", params=_clean(person=person),
                                  body=_clean(fields), idempotency_key=idempotency_key)

    async def get_day_log(self, day: str, person: str | None = None) -> dict[str, Any]:
        """GET /days/{date}/log (02 §2.4 get_day_log): {entries, plan, skipped, totals}."""
        return await self.request("GET", f"/days/{_day(day)}/log", params=_clean(person=person))

    async def delete_food_log(
        self, entry_id: int, person: str | None = None, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """DELETE /food-log/{id} (02 §2.4 delete_food_log)."""
        return await self.request("DELETE", f"/food-log/{_id(entry_id)}", params=_clean(person=person),
                                  idempotency_key=idempotency_key)

    async def search_nutrition(
        self, q: str, limit: int = 20, person: str | None = None,
    ) -> dict[str, Any]:
        """GET /foods/search (02 §2.4 search_nutrition); ``q`` rides httpx's query encoding."""
        return await self.request("GET", "/foods/search",
                                  params=_clean(person=person, q=q, limit=limit))

    async def resolve_nutrition(
        self, components: list[dict[str, Any]], person: str | None = None,
    ) -> dict[str, Any]:
        """POST /foods/resolve (02 §2.4 resolve_nutrition): matched, totals, unresolved; logs nothing."""
        return await self.request("POST", "/foods/resolve", params=_clean(person=person),
                                  body=_clean(components=components))

    # --- 02 §2.4: days --------------------------------------------------------------------------

    async def upsert_daily_summary(
        self, day: str, person: str | None = None, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """POST /days/{date}/recompute (02 §2.4 upsert_daily_summary)."""
        return await self.request("POST", f"/days/{_day(day)}/recompute", params=_clean(person=person),
                                  body={}, idempotency_key=idempotency_key)

    async def get_daily_summaries(
        self, date_from: str | None = None, date_to: str | None = None, person: str | None = None,
    ) -> dict[str, Any]:
        """GET /days?from=&to= (02 §2.4 get_daily_summaries)."""
        params = _clean({"person": person, "from": date_from, "to": date_to})
        return await self.request("GET", "/days", params=params)

    async def day_plan(self, day: str, person: str | None = None) -> dict[str, Any]:
        """GET /days/{date}/plan (02 §2.4 day_plan)."""
        return await self.request("GET", f"/days/{_day(day)}/plan", params=_clean(person=person))

    # --- 02 §2.4: meal plan, dinners, proposals, the week ----------------------------------------

    async def set_meal_plan(
        self, day: str, meal: str, fields: dict[str, Any] | None = None,
        person: str | None = None, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """PUT /meal-plan/{date}/{meal} (02 §2.4 set_meal_plan); dinner is refused, use dinners."""
        path = f"/meal-plan/{_day(day)}/{_choice(meal, MEAL_PLAN_MEALS, 'meal')}"
        return await self.request("PUT", path, params=_clean(person=person), body=_clean(fields),
                                  idempotency_key=idempotency_key)

    async def get_meal_plan(
        self, date_from: str | None = None, days: int = 7, person: str | None = None,
    ) -> dict[str, Any]:
        """GET /meal-plan?from=&days= (02 §2.4 get_meal_plan)."""
        params = _clean({"person": person, "from": date_from, "days": days})
        return await self.request("GET", "/meal-plan", params=params)

    async def clear_meal_plan(
        self, day: str, meal: str, person: str | None = None, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """DELETE /meal-plan/{date}/{meal} (02 §2.4 clear_meal_plan)."""
        path = f"/meal-plan/{_day(day)}/{_choice(meal, MEAL_PLAN_MEALS, 'meal')}"
        return await self.request("DELETE", path, params=_clean(person=person),
                                  idempotency_key=idempotency_key)

    async def set_family_dinner(
        self, day: str, name: str, set_by: str, notes: str | None = None,
        ingredients: list[dict[str, Any]] | None = None, servings: int | None = None,
        effort_min: int | None = None, macros: dict[str, Any] | None = None,
        person: str | None = None, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """PUT /dinners/{date} (02 §2.4 set_family_dinner); ``set_by`` must be a human name."""
        body = _clean(name=name, notes=notes, ingredients=ingredients, servings=servings,
                      effort_min=effort_min, macros=macros, set_by=set_by)
        return await self.request("PUT", f"/dinners/{_day(day)}", params=_clean(person=person),
                                  body=body, idempotency_key=idempotency_key)

    async def get_family_dinners(
        self, date_from: str | None = None, days: int = 14, person: str | None = None,
    ) -> dict[str, Any]:
        """GET /dinners?from=&days= (02 §2.4 get_family_dinners)."""
        params = _clean({"person": person, "from": date_from, "days": days})
        return await self.request("GET", "/dinners", params=params)

    async def clear_family_dinner(
        self, day: str, person: str | None = None, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """DELETE /dinners/{date} (02 §2.4 clear_family_dinner)."""
        return await self.request("DELETE", f"/dinners/{_day(day)}", params=_clean(person=person),
                                  idempotency_key=idempotency_key)

    async def recent_dinners(self, days: int = 21, person: str | None = None) -> dict[str, Any]:
        """GET /dinners/recent?days= (02 §2.4 recent_dinners)."""
        return await self.request("GET", "/dinners/recent", params=_clean(person=person, days=days))

    async def dinner_propose(
        self, day: str, name: str, meal: str = "dinner", for_person: str | None = None,
        notes: str | None = None, ingredients: list[dict[str, Any]] | None = None,
        servings: int | None = None, effort_min: int | None = None,
        macros: dict[str, Any] | None = None, person: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """POST /dinners/proposals (02 §2.4 dinner_propose): any meal; proposer stays dietcoach."""
        body = _clean(date=day, meal=meal, for_person=for_person, name=name, notes=notes,
                      ingredients=ingredients, servings=servings, effort_min=effort_min, macros=macros)
        return await self.request("POST", "/dinners/proposals", params=_clean(person=person),
                                  body=body, idempotency_key=idempotency_key)

    async def dinner_decide(
        self, proposal_id: int, decision: str, reason: str | None = None, meal: str | None = None,
        person: str | None = None, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """POST /dinners/proposals/{id}/decision (02 §2.4 dinner_decide): accept|decline."""
        path = f"/dinners/proposals/{_id(proposal_id)}/decision"
        return await self.request("POST", path, params=_clean(person=person),
                                  body=_clean(decision=decision, reason=reason, meal=meal),
                                  idempotency_key=idempotency_key)

    async def proposals_list(
        self, open_only: bool = True, person: str | None = None, days: int | None = None,
    ) -> dict[str, Any]:
        """GET /dinners/proposals?open=true&days= (02 §2.4 proposals_list).

        HealthHub lists open proposals from today through ``days`` ahead (default 10, max 30).
        """
        params = _clean(person=person, open="true" if open_only else None, days=days)
        return await self.request("GET", "/dinners/proposals", params=params)

    async def week_board(
        self, date_from: str | None = None, days: int = 14, person: str | None = None,
    ) -> dict[str, Any]:
        """GET /board?from=&days= (02 §2.4 week_board)."""
        params = _clean({"person": person, "from": date_from, "days": days})
        return await self.request("GET", "/board", params=params)

    async def plan_week(
        self, slots: list[dict[str, Any]], person: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """POST /plan/week (02 §2.4 plan_week): one call plans the week."""
        return await self.request("POST", "/plan/week", params=_clean(person=person),
                                  body=_clean(slots=slots), idempotency_key=idempotency_key)

    # --- 02 §2.4: shopping, pantry notes, preferences, repertoire --------------------------------

    async def shopping_gap(
        self, date_from: str | None = None, days: int = 7, person: str | None = None,
    ) -> dict[str, Any]:
        """GET /shopping/gap?from=&days= (02 §2.4 shopping_gap)."""
        params = _clean({"person": person, "from": date_from, "days": days})
        return await self.request("GET", "/shopping/gap", params=params)

    async def shopping_add(
        self, item: dict[str, Any], person: str | None = None, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """POST /shopping (02 §2.4 shopping_add); only agent rows are deletable server-side."""
        return await self.request("POST", "/shopping", params=_clean(person=person),
                                  body=_clean(item), idempotency_key=idempotency_key)

    async def shopping_list(self, person: str | None = None, filter_: str | None = None) -> dict[str, Any]:
        """GET /shopping?filter= (02 §2.4 shopping list_get); filter is unchecked, checked or all."""
        return await self.request("GET", "/shopping", params=_clean({"person": person, "filter": filter_}))

    async def shopping_check(
        self, item_id: int, person: str | None = None, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """POST /shopping/{id}/check (02 §2.4 shopping check)."""
        return await self.request("POST", f"/shopping/{_id(item_id)}/check",
                                  params=_clean(person=person), body={},
                                  idempotency_key=idempotency_key)

    async def shopping_remove(
        self, item_id: int, person: str | None = None, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """DELETE /shopping/{id} (02 §2.4 shopping remove)."""
        return await self.request("DELETE", f"/shopping/{_id(item_id)}", params=_clean(person=person),
                                  idempotency_key=idempotency_key)

    async def pantry_update(
        self, note: dict[str, Any], person: str | None = None, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """POST /pantry-notes (02 §2.4 pantry_update)."""
        return await self.request("POST", "/pantry-notes", params=_clean(person=person),
                                  body=_clean(note), idempotency_key=idempotency_key)

    async def pantry_list(self, person: str | None = None) -> dict[str, Any]:
        """GET /pantry-notes (02 §2.4 pantry list)."""
        return await self.request("GET", "/pantry-notes", params=_clean(person=person))

    async def pantry_remove(
        self, note_id: int, person: str | None = None, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """DELETE /pantry-notes/{id} (02 §2.4 pantry remove)."""
        return await self.request("DELETE", f"/pantry-notes/{_id(note_id)}",
                                  params=_clean(person=person), idempotency_key=idempotency_key)

    async def prefs_list(self, person: str | None = None) -> dict[str, Any]:
        """GET /preferences (02 §2.4 prefs_list)."""
        return await self.request("GET", "/preferences", params=_clean(person=person))

    async def pref_set(
        self, pref: dict[str, Any], person: str | None = None, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """POST /preferences (02 §2.4 pref_set); ``applies_to`` says who it is about."""
        return await self.request("POST", "/preferences", params=_clean(person=person),
                                  body=_clean(pref), idempotency_key=idempotency_key)

    async def pref_forget(
        self, pref_id: int, person: str | None = None, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """DELETE /preferences/{id} (02 §2.4 pref_forget)."""
        return await self.request("DELETE", f"/preferences/{_id(pref_id)}",
                                  params=_clean(person=person), idempotency_key=idempotency_key)

    async def repertoire_list(self, person: str | None = None) -> dict[str, Any]:
        """GET /repertoire (02 §2.4 repertoire_list)."""
        return await self.request("GET", "/repertoire", params=_clean(person=person))

    async def repertoire_add(
        self, entry: dict[str, Any], person: str | None = None, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """POST /repertoire (02 §2.4 repertoire add)."""
        return await self.request("POST", "/repertoire", params=_clean(person=person),
                                  body=_clean(entry), idempotency_key=idempotency_key)

    async def repertoire_retire(
        self, entry_id: int, person: str | None = None, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """DELETE /repertoire/{id} (02 §2.4 repertoire retire)."""
        return await self.request("DELETE", f"/repertoire/{_id(entry_id)}",
                                  params=_clean(person=person), idempotency_key=idempotency_key)

    # --- 02 §2.4: memory, thoughts, experiments, reports ----------------------------------------

    async def remember(
        self, key: str, value: str, category: str | None = None, importance: int | None = None,
        person: str | None = None, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """POST /memories (02 §2.4 remember): {key, value, category, importance}."""
        body = _clean(key=key, value=value, category=category, importance=importance)
        return await self.request("POST", "/memories", params=_clean(person=person), body=body,
                                  idempotency_key=idempotency_key)

    async def recall(
        self, q: str | None = None, category: str | None = None, person: str | None = None,
    ) -> dict[str, Any]:
        """GET /memories?q=&category= (02 §2.4 recall)."""
        return await self.request("GET", "/memories",
                                  params=_clean(person=person, q=q, category=category))

    async def forget(
        self, key: str, person: str | None = None, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """DELETE /memories/{key} (02 §2.4 forget): soft delete; the key is percent-encoded."""
        return await self.request("DELETE", f"/memories/{_segment(key)}", params=_clean(person=person),
                                  idempotency_key=idempotency_key)

    async def log_thought(
        self, text: str, person: str | None = None, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """POST /thoughts (02 §2.4 log_thought): {body}."""
        return await self.request("POST", "/thoughts", params=_clean(person=person),
                                  body=_clean(body=text), idempotency_key=idempotency_key)

    async def log_experiment(
        self, fields: dict[str, Any], person: str | None = None, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """POST /experiments (02 §2.4 log_experiment); review_on defaults to +10 days server-side."""
        return await self.request("POST", "/experiments", params=_clean(person=person),
                                  body=_clean(fields), idempotency_key=idempotency_key)

    async def get_experiments(
        self, status: str | None = None, person: str | None = None,
    ) -> dict[str, Any]:
        """GET /experiments?status= (02 §2.4 get experiments)."""
        return await self.request("GET", "/experiments", params=_clean(person=person, status=status))

    async def close_experiment(
        self, experiment_id: int, outcome: str | None = None, person: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """POST /experiments/{id}/close (02 §2.4 close): {outcome}."""
        return await self.request("POST", f"/experiments/{_id(experiment_id)}/close",
                                  params=_clean(person=person), body=_clean(outcome=outcome),
                                  idempotency_key=idempotency_key)

    async def save_report(
        self, day: str, kind: str, body_md: str, person: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """POST /reports (02 §2.4 save_report): kind morning|evening|weekly|nudge."""
        body = _clean(date=day, kind=kind, body_md=body_md)
        return await self.request("POST", "/reports", params=_clean(person=person), body=body,
                                  idempotency_key=idempotency_key)

    async def get_recent_reports(
        self, kind: str | None = None, days: int = 7, person: str | None = None,
    ) -> dict[str, Any]:
        """GET /reports?kind=&days= (02 §2.4 get_recent_reports)."""
        return await self.request("GET", "/reports",
                                  params=_clean(person=person, kind=kind, days=days))

    # --- 02 §2.4: workouts, training, wellness ---------------------------------------------------

    async def log_workout(
        self, day: str, activity_type: str, duration_min: int, activity_name: str | None = None,
        started_at: str | None = None, distance_m: float | None = None,
        calories: float | None = None, avg_hr: int | None = None, max_hr: int | None = None,
        rpe: int | None = None, feeling: str | None = None, notes: str | None = None,
        person: str | None = None, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """POST /workouts (02 §2.4 log_workout); calories NULL → the trigger estimates."""
        body = _clean(date=day, started_at=started_at, activity_type=activity_type,
                      activity_name=activity_name, duration_min=duration_min, distance_m=distance_m,
                      calories=calories, avg_hr=avg_hr, max_hr=max_hr, rpe=rpe, feeling=feeling,
                      notes=notes)
        return await self.request("POST", "/workouts", params=_clean(person=person), body=body,
                                  idempotency_key=idempotency_key)

    async def get_workouts(
        self, date_from: str | None = None, date_to: str | None = None, person: str | None = None,
    ) -> dict[str, Any]:
        """GET /workouts?from=&to= (02 §2.4 get_workouts)."""
        params = _clean({"person": person, "from": date_from, "to": date_to})
        return await self.request("GET", "/workouts", params=params)

    async def amend_workout(
        self, workout_id: int, fields: dict[str, Any], person: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """PATCH /workouts/{id} (02 §2.4 amend workout): NULL leaves a field alone."""
        return await self.request("PATCH", f"/workouts/{_id(workout_id)}",
                                  params=_clean(person=person), body=_clean(fields),
                                  idempotency_key=idempotency_key)

    async def delete_workout(
        self, workout_id: int, person: str | None = None, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """DELETE /workouts/{id} (02 §2.4 delete workout)."""
        return await self.request("DELETE", f"/workouts/{_id(workout_id)}",
                                  params=_clean(person=person), idempotency_key=idempotency_key)

    async def get_training_load(self, person: str | None = None) -> dict[str, Any]:
        """GET /training/load (02 §2.4 get_training_load)."""
        return await self.request("GET", "/training/load", params=_clean(person=person))

    async def set_workout_plan(
        self, fields: dict[str, Any], person: str | None = None, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """POST /training/plan (02 §2.4 set_workout_plan)."""
        return await self.request("POST", "/training/plan", params=_clean(person=person),
                                  body=_clean(fields), idempotency_key=idempotency_key)

    async def get_workout_plan(
        self, date_from: str | None = None, days: int = 14, person: str | None = None,
    ) -> dict[str, Any]:
        """GET /training/plan?from=&days= (02 §2.4 get_workout_plan)."""
        params = _clean({"person": person, "from": date_from, "days": days})
        return await self.request("GET", "/training/plan", params=params)

    async def update_workout_plan(
        self, plan_id: int, fields: dict[str, Any], person: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """PATCH /training/plan/{id} (02 §2.4 update_workout_plan)."""
        return await self.request("PATCH", f"/training/plan/{_id(plan_id)}",
                                  params=_clean(person=person), body=_clean(fields),
                                  idempotency_key=idempotency_key)

    async def get_wellness(
        self, date_from: str | None = None, date_to: str | None = None, person: str | None = None,
    ) -> dict[str, Any]:
        """GET /wellness?from=&to= (02 §2.4 get_wellness): daily rows + the scale snapshot."""
        params = _clean({"person": person, "from": date_from, "to": date_to})
        return await self.request("GET", "/wellness", params=params)

    # --- 02 §2.4: saved foods, micronutrients ----------------------------------------------------

    async def save_food(
        self, fields: dict[str, Any], person: str | None = None, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """POST /saved-foods (02 §2.4 save_food): diet_save_food's fields as JSON objects."""
        return await self.request("POST", "/saved-foods", params=_clean(person=person),
                                  body=_clean(fields), idempotency_key=idempotency_key)

    async def list_foods(
        self, filter: str | None = None, person: str | None = None,
    ) -> dict[str, Any]:
        """GET /saved-foods?filter= (02 §2.4 list_foods)."""
        return await self.request("GET", "/saved-foods", params=_clean(person=person, filter=filter))

    async def delete_saved_food(
        self, name: str, person: str | None = None, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """DELETE /saved-foods/{name} (02 §2.4 delete_saved_food); the name is percent-encoded."""
        return await self.request("DELETE", f"/saved-foods/{_segment(name)}",
                                  params=_clean(person=person), idempotency_key=idempotency_key)

    async def get_micronutrients(
        self, date_from: str | None = None, date_to: str | None = None, person: str | None = None,
    ) -> dict[str, Any]:
        """GET /micronutrients?from=&to= (02 §2.4 get_micronutrients): usable days only."""
        params = _clean({"person": person, "from": date_from, "to": date_to})
        return await self.request("GET", "/micronutrients", params=params)

    # --- 02 §2.4: cycle, chat memory, insights, photos -------------------------------------------

    async def log_period(
        self, day: str, flow_intensity: str, symptoms: list[str] | None = None,
        mood: str | None = None, notes: str | None = None, person: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """POST /cycle/log (02 §2.4 log_period); 403 not_applicable without cycle data."""
        body = _clean(date=day, flow_intensity=flow_intensity, symptoms=symptoms, mood=mood,
                      notes=notes)
        return await self.request("POST", "/cycle/log", params=_clean(person=person), body=body,
                                  idempotency_key=idempotency_key)

    async def delete_period_log(
        self, log_id: int, person: str | None = None, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """DELETE /cycle/log/{id} (02 §2.4 log_period delete)."""
        return await self.request("DELETE", f"/cycle/log/{_id(log_id)}",
                                  params=_clean(person=person), idempotency_key=idempotency_key)

    async def get_cycle(self, person: str | None = None) -> dict[str, Any]:
        """GET /cycle (02 §2.4 log_period get): {status, did, logs_that_day, cycle}."""
        return await self.request("GET", "/cycle", params=_clean(person=person))

    async def get_chat_turns(self, limit: int = 3, person: str | None = None) -> dict[str, Any]:
        """GET /chat/turns?limit= (02 §2.4 chat memory): the newest turns in time order."""
        return await self.request("GET", "/chat/turns", params=_clean(person=person, limit=limit))

    async def save_chat_turn(
        self, sent_at: str, user_text: str, reply_text: str, photo_note: str | None = None,
        writes: list[str] | None = None, run_ref: str | None = None, person: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """POST /chat/turns (02 §2.4 Save Turn); ``run_ref`` is stored as execution_id."""
        body = _clean(sent_at=sent_at, user_text=user_text, photo_note=photo_note,
                      reply_text=reply_text, writes=writes, run_ref=run_ref)
        return await self.request("POST", "/chat/turns", params=_clean(person=person), body=body,
                                  idempotency_key=idempotency_key)

    async def get_chat_note(self, person: str | None = None) -> dict[str, Any]:
        """GET /chat/note (02 §2.4 chat memory): the running note."""
        return await self.request("GET", "/chat/note", params=_clean(person=person))

    async def put_chat_note(
        self, summary: str, through_turn_id: int, person: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """PUT /chat/note (02 §2.4 Save Note); an older through_turn_id answers {"stale": true}."""
        body = _clean(summary=summary, through_turn_id=through_turn_id)
        return await self.request("PUT", "/chat/note", params=_clean(person=person), body=body,
                                  idempotency_key=idempotency_key)

    async def put_insight(
        self, tab: str, day: str, body_md: str, person: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """PUT /insights/{tab}/{date} (02 §2.4 tab insights); tab is one of 05 §5.5's eight."""
        path = f"/insights/{_choice(tab, INSIGHT_TABS, 'tab')}/{_day(day)}"
        return await self.request("PUT", path, params=_clean(person=person),
                                  body=_clean(body_md=body_md), idempotency_key=idempotency_key)

    async def stash_photo(
        self, data_b64: str, mime: str, person: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """POST /photos (02 §2.4 photo stash): {data_b64, mime} → {photo_path}."""
        return await self.request("POST", "/photos", params=_clean(person=person),
                                  body=_clean(data_b64=data_b64, mime=mime),
                                  idempotency_key=idempotency_key)

    # --- 02 §2.5: sync config, ingest, weigh-ins, finalise, maintenance ----------------------
    # Scope names follow the 02 §2.5 table; the server enforces them, the client only
    # documents them. ``person`` rides as a query parameter on every route, the HB-06b
    # convention (02 §2.2 allows query or body; noted as a drift point for HB-06r).

    async def get_sync_config(self, person: str | None = None) -> dict[str, Any]:
        """GET /sync/config (02 §2.5, ingest scope): the HA entity mapping sync reads."""
        return await self.request("GET", "/sync/config", params=_clean(person=person))

    async def ingest_workouts(
        self, workouts: list[dict[str, Any]], person: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """POST /ingest/workouts (02 §2.5, ingest scope): Garmin/Pebble activities;
        the server upserts ON CONFLICT (garmin_activity_id) DO NOTHING (rule 26)."""
        return await self.request("POST", "/ingest/workouts", params=_clean(person=person),
                                  body=_clean(workouts=workouts), idempotency_key=idempotency_key)

    async def ingest_movement(
        self, day: str, steps: int, active_kcal: float, source: str,
        baseline_kcal: float | None = None, credit_factor: float | None = None,
        person: str | None = None, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """POST /ingest/movement (02 §2.5, ingest scope): the day's movement fields."""
        body = _clean(date=day, steps=steps, active_kcal=active_kcal, source=source,
                      baseline_kcal=baseline_kcal, credit_factor=credit_factor)
        return await self.request("POST", "/ingest/movement", params=_clean(person=person),
                                  body=body, idempotency_key=idempotency_key)

    async def ingest_wellness(
        self, day: str, fields: dict[str, Any], source: str, person: str | None = None,
        idempotency_key: str | None = None, sleep_state: str | None = None,
        garmin_freshness: str | None = None, raw: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """POST /ingest/wellness (02 §2.5, ingest scope); newest non-null per column
        wins server-side (rule 41). ``fields`` stays nested; the HH-09a optional keys
        (sleep_state, garmin_freshness, raw) are sent only when given."""
        body = _clean({"date": day, "fields": fields, "source": source},
                      sleep_state=sleep_state, garmin_freshness=garmin_freshness, raw=raw)
        return await self.request("POST", "/ingest/wellness", params=_clean(person=person),
                                  body=body, idempotency_key=idempotency_key)

    async def ingest_pebble(
        self, days: list[dict[str, Any]] | None = None,
        sessions: list[dict[str, Any]] | None = None,
        person: str | None = None, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """POST /ingest/pebble (02 §2.5, ingest scope): the HH-09a contract body
        {days, sessions} (PebbleDay/PebbleSession rows; the server forbids extra
        keys). Both lists default to empty, so {} is a valid no-op ingest."""
        body = _clean(days=days if days is not None else [],
                      sessions=sessions if sessions is not None else [])
        return await self.request("POST", "/ingest/pebble", params=_clean(person=person),
                                  body=body, idempotency_key=idempotency_key)

    async def ingest_manual_bp(
        self, measured_at: str, systolic: int, diastolic: int, pulse: int | None = None,
        person: str | None = None, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """POST /ingest/manual/bp (02 §2.5, write scope): appends to raw->'bp_readings'
        and recomputes the day's columns server-side."""
        body = _clean(measured_at=measured_at, systolic=systolic, diastolic=diastolic, pulse=pulse)
        return await self.request("POST", "/ingest/manual/bp", params=_clean(person=person),
                                  body=body, idempotency_key=idempotency_key)

    async def ingest_manual_body_comp(
        self, day: str, body_fat_pct: float | None = None, muscle_mass_kg: float | None = None,
        person: str | None = None, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """POST /ingest/manual/body-comp (02 §2.5, write scope); the server stamps
        body_composition_source='manual'."""
        body = _clean(date=day, body_fat_pct=body_fat_pct, muscle_mass_kg=muscle_mass_kg)
        return await self.request("POST", "/ingest/manual/body-comp", params=_clean(person=person),
                                  body=body, idempotency_key=idempotency_key)

    async def ingest_manual_symptom(
        self, day: str, symptom: str, severity: int, notes: str | None = None,
        person: str | None = None, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """POST /ingest/manual/symptom (02 §2.5, write scope): one symptom store, the
        same function as /lifehub/symptoms (HH-13)."""
        body = _clean(date=day, symptom=symptom, severity=severity, notes=notes)
        return await self.request("POST", "/ingest/manual/symptom", params=_clean(person=person),
                                  body=body, idempotency_key=idempotency_key)

    async def get_latest_weigh_in(self, person: str | None = None) -> dict[str, Any]:
        """GET /weigh-ins/latest (02 §2.5, read scope): the scale snapshot the weigh-in
        poll watches for a new entry."""
        return await self.request("GET", "/weigh-ins/latest", params=_clean(person=person))

    async def finalise(
        self, days: int = 3, person: str | None = None, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """POST /finalise (02 §2.5, ingest scope): the daily finalise roll-up."""
        return await self.request("POST", "/finalise", params=_clean(person=person),
                                  body=_clean(days=days), idempotency_key=idempotency_key)

    async def refresh_nutrient_cache(
        self, person: str | None = None, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """POST /maintenance/refresh-nutrient-cache (02 §2.5, ingest scope); the server
        answers 429 when called twice within 5 minutes."""
        return await self.request("POST", "/maintenance/refresh-nutrient-cache",
                                  params=_clean(person=person),
                                  idempotency_key=idempotency_key)

    # --- 02 §2.5: reminders -------------------------------------------------------------------

    async def get_reminders(self, person: str | None = None) -> dict[str, Any]:
        """GET /reminders (02 §2.5, read scope): as /api/reminders."""
        return await self.request("GET", "/reminders", params=_clean(person=person))

    async def add_reminder(
        self, reminder: dict[str, Any], person: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """POST /reminders (02 §2.5, write scope): as /api/reminders."""
        return await self.request("POST", "/reminders", params=_clean(person=person),
                                  body=_clean(reminder), idempotency_key=idempotency_key)

    async def delete_reminder(
        self, reminder_id: int, person: str | None = None, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """DELETE /reminders/{id} (02 §2.5, write scope)."""
        return await self.request("DELETE", f"/reminders/{_id(reminder_id)}",
                                  params=_clean(person=person), idempotency_key=idempotency_key)

    async def claim_reminders(
        self, grace_min: int = 2, person: str | None = None, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """POST /reminders/claim (02 §2.5, ingest scope): {due:[{dispatch_id, reminder_id,
        body, …}]}; each due reminder gets one permanent dispatch row.

        The server claims for the token's subject only, never for can_act_for (02 §2.5),
        so ``person`` rides along for convention with the other routes but a caller must
        not rely on it here.
        """
        return await self.request("POST", "/reminders/claim", params=_clean(person=person),
                                  body=_clean(grace_min=grace_min), idempotency_key=idempotency_key)

    async def mark_reminder_sent(
        self, dispatch_id: int, status: str, error: str | None = None,
        person: str | None = None, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """POST /reminders/{dispatch_id}/sent (02 §2.5, ingest scope): status sent|failed,
        with the error text when failed."""
        path = f"/reminders/{_id(dispatch_id)}/sent"
        return await self.request("POST", path, params=_clean(person=person),
                                  body=_clean(status=status, error=error),
                                  idempotency_key=idempotency_key)

    # --- 02 §2.5: cycle advice and settings, auto-log; activity, oxygen, derived ---------------

    async def put_cycle_advice(
        self, day: str, phase: str, advice: str, hormonal_summary: str | None = None,
        person: str | None = None, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """PUT /cycle/advice/{date} (02 §2.5, write scope): {phase, advice,
        hormonal_summary} over health_cycle_advice; replaces the old Life Hub write."""
        body = _clean(phase=phase, advice=advice, hormonal_summary=hormonal_summary)
        return await self.request("PUT", f"/cycle/advice/{_day(day)}", params=_clean(person=person),
                                  body=body, idempotency_key=idempotency_key)

    async def get_cycle_settings(self, person: str | None = None) -> dict[str, Any]:
        """GET /cycle/settings (02 §2.5, read scope): settings.period_tracking_active."""
        return await self.request("GET", "/cycle/settings", params=_clean(person=person))

    async def cycle_auto_log(
        self, day: str, person: str | None = None, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """POST /cycle/auto-log (02 §2.5, write scope per the table): the server logs
        only when tracking is active and no log exists that day — flow Medium, note
        'Auto-logged by Hale'."""
        return await self.request("POST", "/cycle/auto-log", params=_clean(person=person),
                                  body=_clean(date=day), idempotency_key=idempotency_key)

    async def get_activity_hourly(
        self, days: int = 14, person: str | None = None,
    ) -> dict[str, Any]:
        """GET /activity/hourly?days= (02 §2.5, read scope): the /api/activity/hourly
        proxy; HA is a soft dependency, so a failure answers 200 with an error field."""
        return await self.request("GET", "/activity/hourly", params=_clean(person=person, days=days))

    async def get_oxygen(self, person: str | None = None) -> dict[str, Any]:
        """GET /oxygen (02 §2.5, read scope): the /api/oxygen proxy; not_applicable for
        people without SpO₂ data."""
        return await self.request("GET", "/oxygen", params=_clean(person=person))

    async def get_derived(self, range: str = "7d", person: str | None = None) -> dict[str, Any]:
        """GET /derived?range= (02 §2.5, read scope): the /api/derived proxy —
        Pebble-derived resting HR and stress."""
        return await self.request("GET", "/derived", params=_clean(person=person, range=range))


    # --- HH-13: Life Hub routes (11 §11.5) -----------------------------------------------------

    async def lifehub_mood_list(
        self, limit: int = 30, person: str | None = None,
    ) -> dict[str, Any]:
        """GET /lifehub/mood (HH-13, read scope): {mood:[{date, mood}]}, newest first."""
        return await self.request("GET", "/lifehub/mood",
                                  params=_clean(person=person, limit=limit))

    async def lifehub_mood_log(
        self, mood: str, day: str | None = None, person: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """POST /lifehub/mood (HH-13, write scope): upsert the day's mood per person+date."""
        return await self.request("POST", "/lifehub/mood", params=_clean(person=person),
                                  body=_clean(date=day, mood=mood),
                                  idempotency_key=idempotency_key)

    async def lifehub_water_list(
        self, limit: int = 30, person: str | None = None,
    ) -> dict[str, Any]:
        """GET /lifehub/water (HH-13, read scope): {water:[{date, water_intake_ml}]}."""
        return await self.request("GET", "/lifehub/water",
                                  params=_clean(person=person, limit=limit))

    async def lifehub_water_add(
        self, amount: int, day: str | None = None, person: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """POST /lifehub/water (HH-13, write scope): add millilitres, answers the day's total."""
        return await self.request("POST", "/lifehub/water", params=_clean(person=person),
                                  body=_clean(date=day, amount=amount),
                                  idempotency_key=idempotency_key)

    async def lifehub_symptom_list(
        self, limit: int = 100, person: str | None = None,
    ) -> dict[str, Any]:
        """GET /lifehub/symptoms (HH-13, read scope): {symptoms:[…]}."""
        return await self.request("GET", "/lifehub/symptoms",
                                  params=_clean(person=person, limit=limit))

    async def lifehub_symptom_add(
        self, symptom: str, severity: int | None = None, onset_at: str | None = None,
        notes: str | None = None, person: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """POST /lifehub/symptoms (HH-13, write scope): one symptom store with manual ingest."""
        body = _clean(symptom=symptom, severity=severity, onset_at=onset_at, notes=notes)
        return await self.request("POST", "/lifehub/symptoms", params=_clean(person=person),
                                  body=body, idempotency_key=idempotency_key)

    async def lifehub_medication_list(
        self, limit: int = 100, person: str | None = None,
    ) -> dict[str, Any]:
        """GET /lifehub/medications (HH-13, read scope): {medications:[…]}."""
        return await self.request("GET", "/lifehub/medications",
                                  params=_clean(person=person, limit=limit))

    async def lifehub_medication_add(
        self, name: str, dosage: str | None = None, taken_at: str | None = None,
        person: str | None = None, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """POST /lifehub/medications (HH-13, write scope): one medication taken."""
        return await self.request("POST", "/lifehub/medications", params=_clean(person=person),
                                  body=_clean(name=name, dosage=dosage, taken_at=taken_at),
                                  idempotency_key=idempotency_key)

    async def lifehub_energy_list(
        self, days: int = 1, day: str | None = None, person: str | None = None,
    ) -> dict[str, Any]:
        """GET /lifehub/energy-events (HH-13, read scope): a 1-30 day window ending on day."""
        return await self.request("GET", "/lifehub/energy-events",
                                  params=_clean(person=person, date=day, days=days))

    async def lifehub_energy_add(
        self, timepoint: str, day: str | None = None, energy_level: int | None = None,
        pain_level: int | None = None, sleep_quality: int | None = None,
        trigger_description: str | None = None, hyper_duration_mins: int | None = None,
        crash_severity: int | None = None, recovery_hours: int | None = None,
        had_crash: bool | None = None, day_rating: int | None = None,
        notes: str | None = None, source: str | None = None, person: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """POST /lifehub/energy-events (HH-13, write scope): upsert per (date, timepoint)."""
        body = _clean(date=day, timepoint=timepoint, energy_level=energy_level,
                      pain_level=pain_level, sleep_quality=sleep_quality,
                      trigger_description=trigger_description,
                      hyper_duration_mins=hyper_duration_mins,
                      crash_severity=crash_severity, recovery_hours=recovery_hours,
                      had_crash=had_crash, day_rating=day_rating, notes=notes, source=source)
        return await self.request("POST", "/lifehub/energy-events", params=_clean(person=person),
                                  body=body, idempotency_key=idempotency_key)

    async def lifehub_insight_put(
        self, day: str, insight: str, trend_analysis: Any = None,
        recommendations: str | None = None, person: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """PUT /lifehub/daily-insight (HH-13, write scope): upsert by date (date-keyed table)."""
        body = _clean(date=day, insight=insight, trend_analysis=trend_analysis,
                      recommendations=recommendations)
        return await self.request("PUT", "/lifehub/daily-insight", params=_clean(person=person),
                                  body=body, idempotency_key=idempotency_key)


def compact(
    payload: Any, *, caps: dict[str, int] | None = None, max_chars: int = MAX_RESULT_CHARS,
) -> Any:
    """Compact one tool result (06 §6.1): drop nulls, round floats to 1 dp, cap the
    known lists by their key, and keep the JSON within ``max_chars`` by trimming the
    longest strings and then list tails. Integers, booleans and strings are kept."""
    cleaned = _compact(payload, LIST_CAPS if caps is None else caps, None)
    return _fit(cleaned, max_chars)


def _compact(value: Any, caps: dict[str, int], key: str | None) -> Any:
    if isinstance(value, dict):
        return {name: _compact(item, caps, name) for name, item in value.items() if item is not None}
    if isinstance(value, list):
        items = [_compact(item, caps, key) for item in value if item is not None]
        cap = caps.get(key) if key is not None else None
        return items[:cap] if cap is not None else items
    if isinstance(value, bool):
        return value
    if isinstance(value, float):
        return round(value, 1)
    return value


def _fit(value: Any, max_chars: int) -> Any:
    """Trim until the JSON fits: the longest strings first, then list tails.

    Every round shrinks the structure, so this terminates; when nothing is left to
    trim (a budget smaller than the JSON skeleton itself) the structure is returned
    as it stands.
    """
    while True:
        text = json.dumps(value, ensure_ascii=False)
        excess = len(text) - max_chars
        if excess <= 0:
            return value
        spot = _longest_string(value)
        if spot is not None:
            parent, key, current = spot
            keep = max(0, len(current) - excess - 1)
            parent[key] = (current[:keep] + "…") if keep else ""
            continue
        if not _drop_tail(value, excess):
            return value


def _longest_string(value: Any) -> tuple[Any, Any, str] | None:
    """The longest non-empty string in the structure, as (container, key, text)."""
    best: tuple[Any, Any, str] | None = None
    stack = [value]
    while stack:
        node = stack.pop()
        children = node.items() if isinstance(node, dict) else enumerate(node) if isinstance(node, list) else ()
        for key, child in children:
            if isinstance(child, str):
                if child and (best is None or len(child) > len(best[2])):
                    best = (node, key, child)
            elif isinstance(child, (dict, list)):
                stack.append(child)
    return best


def _drop_tail(value: Any, excess: int) -> bool:
    """Drop enough tail items of the longest list to cover the excess; False if none."""
    longest: list[Any] | None = None
    stack = [value]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            stack.extend(item for item in node.values() if isinstance(item, (dict, list)))
        elif isinstance(node, list):
            if node and (longest is None or len(node) > len(longest)):
                longest = node
            stack.extend(item for item in node if isinstance(item, (dict, list)))
    if longest is None:
        return False
    per_item = max(1, len(json.dumps(longest, ensure_ascii=False)) // len(longest))
    del longest[-max(1, -(-excess // per_item)):]
    return True
