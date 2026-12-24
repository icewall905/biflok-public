"""Deterministic Track guard rules and goal progress (HB-29, 05 §5.9-§5.10).

Pure, table-driven rules over HealthHub context blocks. Every rule returns a
Finding(id, severity 1-3, evidence) or None. The handler applies the 3-day cool-down,
drops logging_gap/trend_off_target on an eating-disorder fact (07 §7.1), and selects at
most the two highest-severity findings for one short model call.
"""
from __future__ import annotations
import math
from dataclasses import dataclass
from datetime import date, timedelta
from types import SimpleNamespace
from typing import Any, Iterable, Mapping, Sequence
from . import principles as health_principles
COOLDOWN_DAYS = 3
MAX_FINDINGS = 2
ED_SUPPRESSED = frozenset({"logging_gap", "trend_off_target"})
SEVERITIES = {"logging_gap": 2, "trend_off_target": 2, "protein_under": 1, "fiber_under": 1,
              "training_spike": 2, "training_gap": 1, "sleep_debt": 2, "bp_raised": 3,
              "experiment_due": 1, "goal_at_risk": 2}
RULE_ORDER = tuple(SEVERITIES)

@dataclass(frozen=True)
class Finding:
    id: str
    severity: int
    evidence: dict[str, Any]
    def as_dict(self) -> dict[str, Any]:
        return {"id": self.id, "severity": self.severity, "evidence": self.evidence}

def _num(v: Any) -> float | None:
    if isinstance(v, bool) or v is None: return None
    try: n = float(v)
    except (TypeError, ValueError): return None
    return n if math.isfinite(n) else None
def _day(v: Any) -> date | None:
    try: return date.fromisoformat(str(v)[:10]) if v else None
    except (TypeError, ValueError): return None
def _m(v: Any) -> Mapping[str, Any]:
    return v if isinstance(v, Mapping) else {}
def _rows(blocks: Mapping[str, Any], key: str) -> list[Mapping[str, Any]]:
    raw = blocks.get(key) if isinstance(blocks, Mapping) else None
    if isinstance(raw, Mapping): raw = raw.get("plan") if key == "workout_plan" else None
    return [r for r in raw if isinstance(r, Mapping)] if isinstance(raw, list) else []
def _partial(row: Mapping[str, Any]) -> bool:
    v = row.get("partial")
    return v is True or str(v).strip().lower() in ("true", "1", "yes")
def _complete(blocks: Mapping[str, Any]) -> list[tuple[date, Mapping[str, Any]]]:
    out = []
    for row in _rows(blocks, "summaries"):
        day = _day(row.get("date"))
        if day is not None and not _partial(row) and _num(row.get("kcal_in")) is not None:
            out.append((day, row))
    return sorted(out, key=lambda item: item[0], reverse=True)

def logging_gap(blocks: Mapping[str, Any], today: date) -> Finding | None:
    days = {day for day, _ in _complete(blocks)}
    # Today's row is always partial at 13:00, so the window is the two days before it.
    window = [today - timedelta(days=2), today - timedelta(days=1)]
    if any(day in days for day in window): return None
    return Finding("logging_gap", 2, {"window_days": 2,
                   "dates": [d.isoformat() for d in window], "complete_days": 0})

def _rate_over(rows: list[tuple[date, float]], end: date, span: int) -> float | None:
    eligible = [(day, avg) for day, avg in rows if day <= end]
    if not eligible: return None
    latest_day, latest_avg = eligible[-1]
    cutoff = latest_day - timedelta(days=span)
    ref = next((item for item in reversed(eligible) if item[0] <= cutoff), None)
    if ref is None: return None
    gap = (latest_day - ref[0]).days
    if gap < span * 0.6: return None
    return (latest_avg - ref[1]) / gap * 7.0

def trend_off_target(blocks: Mapping[str, Any], today: date) -> Finding | None:
    rows = sorted((day, avg) for row in _rows(blocks, "weight")
                  if (day := _day(row.get("date"))) is not None and day <= today
                  and (avg := _num(row.get("avg_7d"))) is not None)
    target = _num(_m(blocks.get("profile")).get("target_rate_kg_wk"))
    if not rows or target is None or abs(target) < 1e-9: return None
    end = rows[-1][0]
    current, previous = _rate_over(rows, end, 14), _rate_over(rows, end - timedelta(days=7), 14)
    if current is None or previous is None: return None
    expected = -target  # target positive = losing; trend rate negative = losing
    limit = 0.5 * abs(expected)
    if abs(current - expected) <= limit + 1e-9 or abs(previous - expected) <= limit + 1e-9:
        return None
    deviation = max(abs(current - expected), abs(previous - expected)) / abs(expected) * 100
    return Finding("trend_off_target", 2, {
        "rate_14d_kg_wk": round(current, 2), "rate_14d_kg_wk_prev": round(previous, 2),
        "target_rate_kg_wk": target, "deviation_pct": round(deviation, 1)})

def protein_under(blocks: Mapping[str, Any], today: date) -> Finding | None:
    last7 = _complete(blocks)[:7]
    if len(last7) < 7: return None
    default_floor = _num(_m(blocks.get("profile")).get("protein_floor_g"))
    below, floor_seen = [], default_floor
    for day, row in last7:
        protein = _num(row.get("protein_g"))
        floor = _num(row.get("protein_floor_g"))
        if floor is None: floor = default_floor
        if floor is not None: floor_seen = floor
        if protein is not None and floor is not None and protein < floor:
            below.append(day.isoformat())
    if len(below) < 4: return None
    return Finding("protein_under", 1, {"below_days": len(below), "days_checked": 7,
                   "floor_g": floor_seen, "dates": sorted(below)})

def fiber_under(blocks: Mapping[str, Any], today: date, target_g: float | None) -> Finding | None:
    target = _num(target_g)
    if target is None or target <= 0: return None
    last7 = _complete(blocks)[:7]
    if len(last7) < 7: return None
    below = [day.isoformat() for day, row in last7
             if (fiber := _num(row.get("fiber_g"))) is not None and fiber < target]
    if len(below) < 5: return None
    return Finding("fiber_under", 1, {"below_days": len(below), "days_checked": 7,
                   "target_g": target, "dates": sorted(below)})

def fiber_target_from_principles(active: Iterable[Any]) -> tuple[float | None, str | None]:
    """The first active principle with a positive fiber_g_min target."""
    for item in active:
        pack = item[1] if isinstance(item, tuple) and len(item) == 2 else item
        targets = pack.get("targets") if isinstance(pack, Mapping) else getattr(pack, "targets", None)
        value = _num(_m(targets).get("fiber_g_min"))
        if value is not None and value > 0:
            key = pack.get("id") if isinstance(pack, Mapping) else getattr(pack, "id", None)
            return value, str(key) if key is not None else None
    return None, None

def training_spike(blocks: Mapping[str, Any], today: date) -> Finding | None:
    t = _m(blocks.get("training"))
    load, prev = _num(t.get("load_7d")), _num(t.get("load_prev_7d"))
    if load is None or prev is None or load < 0 or prev <= 0 or load <= 1.3 * prev + 1e-9:
        return None
    return Finding("training_spike", 2, {"load_7d": load, "load_prev_7d": prev,
                   "ratio": round(load / prev, 2) if prev > 0 else None})

def _planned_frequency(blocks: Mapping[str, Any], today: date) -> float | None:
    t = _m(blocks.get("training"))
    for key in ("planned_frequency", "planned_sessions_per_week", "sessions_planned_per_week"):
        value = _num(t.get(key))
        if value is not None: return value
    plan = _rows(blocks, "workout_plan")
    if not plan: return None
    count = 0
    for row in plan:
        if str(row.get("status") or "planned").strip().lower() not in ("planned", "moved"):
            continue
        day = _day(row.get("date"))
        if day is None or today <= day <= today + timedelta(days=6): count += 1
    return float(count) if count else None

def training_gap(blocks: Mapping[str, Any], today: date) -> Finding | None:
    days_since = _num(_m(blocks.get("training")).get("days_since_last"))
    frequency = _planned_frequency(blocks, today)
    if days_since is None or frequency is None or frequency <= 0 or days_since < frequency * 2:
        return None
    return Finding("training_gap", 1, {"days_since_last": days_since,
                   "planned_frequency": frequency, "threshold_days": frequency * 2})

def _sleep_measured(row: Mapping[str, Any]) -> bool:
    source, model = row.get("sleep_score_source"), row.get("score_model")
    if source is not None: return str(source).strip().lower() == "measured"
    if model is not None: return str(model).strip().lower() == "measured"
    return _num(row.get("sleep_score")) is not None
def _sleep_watch(row: Mapping[str, Any]) -> str | None:
    for key in ("sleep_source", "sleep_watch", "watch", "device", "source"):
        if row.get(key) not in (None, ""): return str(row.get(key)).strip().lower()
    return None

def sleep_debt(blocks: Mapping[str, Any], today: date) -> Finding | None:
    by_day: dict[date, Mapping[str, Any]] = {}
    for row in _rows(blocks, "wellness"):
        day = _day(row.get("date"))
        if day is not None and day <= today and day not in by_day: by_day[day] = row
    dates = sorted(by_day, reverse=True)[:5]
    if len(dates) < 5: return None
    nights = [(day, by_day[day]) for day in dates]
    measured = [(day, row) for day in dates for row in [by_day[day]] if _sleep_measured(row)]
    watch = next((w for _, row in measured if (w := _sleep_watch(row))), None)
    selected = [(day, row) for day, row in measured
                if watch is None or _sleep_watch(row) in (None, watch)]
    low = [day.isoformat() for day, row in selected
           if (score := _num(row.get("sleep_score"))) is not None and score < 60]
    if len(low) < 3: return None
    return Finding("sleep_debt", 2, {"low_nights": len(low), "nights_checked": 5,
                   "threshold": 60, "dates": sorted(low), "watch": watch})

def _bp_readings(blocks: Mapping[str, Any], today: date) -> list[tuple[date, float, float]]:
    start = today - timedelta(days=6)
    rows, found = _rows(blocks, "bp"), []
    if rows:
        for row in rows:
            day = _day(row.get("date"))
            if day is None or not (start <= day <= today): continue
            inner = row.get("readings") if isinstance(row.get("readings"), list) else []
            for item in inner:
                if not isinstance(item, Mapping): continue
                sys = _num(item.get("sys") if item.get("sys") is not None else item.get("systolic"))
                dia = _num(item.get("dia") if item.get("dia") is not None else item.get("diastolic"))
                if sys is not None and dia is not None: found.append((day, sys, dia))
            if not inner:
                sys = _num(row.get("systolic") if row.get("systolic") is not None else row.get("bp_systolic"))
                dia = _num(row.get("diastolic") if row.get("diastolic") is not None else row.get("bp_diastolic"))
                if sys is not None and dia is not None: found.append((day, sys, dia))
        return found
    for row in _rows(blocks, "wellness"):
        day = _day(row.get("date"))
        sys, dia = _num(row.get("bp_systolic")), _num(row.get("bp_diastolic"))
        if day is not None and start <= day <= today and sys is not None and dia is not None:
            found.append((day, sys, dia))
    return found

def bp_raised(blocks: Mapping[str, Any], today: date) -> Finding | None:
    readings = _bp_readings(blocks, today)
    if len(readings) < 3: return None
    sys_avg = sum(item[1] for item in readings) / len(readings)
    dia_avg = sum(item[2] for item in readings) / len(readings)
    if sys_avg < 135 and dia_avg < 85: return None
    high_days = [day for day, sys, dia in readings if sys >= 180 or dia >= 110]
    doctor_today = any(high_days.count(day) >= 2 for day in set(high_days))
    band = "high" if sys_avg >= 160 or dia_avg >= 100 else "raised"
    return Finding("bp_raised", 3, {
        "systolic_avg": round(sys_avg, 1), "diastolic_avg": round(dia_avg, 1),
        "readings_count": len(readings), "window_days": 7, "band": band,
        "book_doctor": band == "high", "doctor_today": doctor_today,
        "from": min(item[0] for item in readings).isoformat(),
        "to": max(item[0] for item in readings).isoformat()})

def experiment_due(blocks: Mapping[str, Any], today: date) -> Finding | None:
    due = []
    for row in _rows(blocks, "experiments"):
        status = str(row.get("status") or "active").strip().lower()
        review = _day(row.get("review_on"))
        if status in ("active", "planned", "open") and review is not None and review <= today:
            due.append((review, row))
    if not due: return None
    due.sort(key=lambda item: (item[0], str(item[1].get("id") or "")))
    items = [{"id": row.get("id"),
              "hypothesis": row.get("hypothesis") or row.get("title") or row.get("tactic"),
              "review_on": review.isoformat(), "days_overdue": (today - review).days}
             for review, row in due]
    return Finding("experiment_due", 1, {"count": len(items),
                   "oldest_review_on": items[0]["review_on"], "experiments": items})

def _projection(row: Mapping[str, Any], today: date) -> dict[str, Any] | None:
    start_on, target_on = _day(row.get("start_on")), _day(row.get("target_on"))
    start, target = _num(row.get("start_value")), _num(row.get("target_value"))
    if start_on is None or target_on is None or start is None or target is None or target == start:
        return None
    total_days, elapsed = (target_on - start_on).days, (today - start_on).days
    if total_days <= 0 or elapsed <= 0: return None
    current = _num(row.get("current_value"))
    if current is None:
        pct = _num(row.get("progress_pct"))
        if pct is None: return None
        current = start + (target - start) * pct / 100.0
    rate, remaining = (current - start) / elapsed, target - current
    if rate == 0 or (remaining != 0 and rate * remaining <= 0):
        return {"projected_on": None, "overrun_pct": None, "at_risk": True,
                "start_on": start_on, "target_on": target_on, "current_value": current}
    projected_days = elapsed + max(0.0, remaining / rate)
    projected_on = start_on + timedelta(days=round(projected_days))
    overrun = (projected_days - total_days) / total_days
    return {"projected_on": projected_on, "overrun_pct": round(overrun * 100, 1),
            "at_risk": overrun > 0.15 + 1e-9, "start_on": start_on,
            "target_on": target_on, "current_value": current}

def goal_at_risk(blocks: Mapping[str, Any], today: date, goals: Sequence[Any] = ()) -> Finding | None:
    candidates = []
    for item in goals:
        row = item.model_dump(mode="json") if hasattr(item, "model_dump") else dict(item) \
            if isinstance(item, Mapping) else {}
        if str(row.get("status") or "active").strip().lower() != "active": continue
        projection = _projection(row, today)
        if projection is not None and projection["at_risk"]: candidates.append((row, projection))
    if not candidates: return None
    candidates.sort(key=lambda pair: (pair[1]["overrun_pct"] is None,
                                      -(pair[1]["overrun_pct"] or 0), str(pair[0].get("title") or "")))
    row, proj = candidates[0]
    return Finding("goal_at_risk", 2, {
        "count": len(candidates), "goal_id": row.get("id"), "title": row.get("title"),
        "metric": row.get("metric"), "start_value": row.get("start_value"),
        "target_value": row.get("target_value"), "current_value": proj["current_value"],
        "start_on": proj["start_on"].isoformat(), "target_on": proj["target_on"].isoformat(),
        "projected_on": proj["projected_on"].isoformat() if proj["projected_on"] else None,
        "overrun_pct": proj["overrun_pct"]})

def _fact_model(fact: Any) -> Any:
    if isinstance(fact, Mapping):
        return SimpleNamespace(deleted_at=fact.get("deleted_at"), kind=fact.get("kind"),
                               title=fact.get("title") or "", detail=fact.get("detail") or "")
    return fact
def sort_findings(findings: Iterable[Finding]) -> list[Finding]:
    rank = {name: index for index, name in enumerate(RULE_ORDER)}
    return sorted(findings, key=lambda f: (-f.severity, rank.get(f.id, len(rank)), f.id))
def evaluate(blocks: Mapping[str, Any], today: date, *, facts: Iterable[Any] = (),
             goals: Sequence[Any] = (), fiber_target_g: float | None = None) -> list[Finding]:
    """Evaluate every Track guard rule for one person, sorted by severity."""
    blocks = blocks if isinstance(blocks, Mapping) else {}
    ed = health_principles.has_eating_disorder([_fact_model(fact) for fact in facts])
    found = [logging_gap(blocks, today), trend_off_target(blocks, today),
             protein_under(blocks, today), fiber_under(blocks, today, fiber_target_g),
             training_spike(blocks, today), training_gap(blocks, today),
             sleep_debt(blocks, today), bp_raised(blocks, today),
             experiment_due(blocks, today), goal_at_risk(blocks, today, goals)]
    return sort_findings(f for f in found if f is not None and not (ed and f.id in ED_SUPPRESSED))
def select_findings(findings: Sequence[Finding], limit: int = MAX_FINDINGS) -> list[Finding]:
    """The highest-severity findings (at most limit) for the one nudge call."""
    return sort_findings(findings)[:max(0, limit)]
def apply_cooldown(findings: Sequence[Finding], last_fired: Mapping[str, Any] | None,
                   today: date) -> list[Finding]:
    """Drop findings whose id fired within the last COOLDOWN_DAYS days."""
    history = last_fired if isinstance(last_fired, Mapping) else {}
    kept = []
    for finding in sort_findings(findings):
        last = _day(history.get(finding.id))
        if last is not None and 0 <= (today - last).days < COOLDOWN_DAYS: continue
        kept.append(finding)
    return kept
def record_fired(last_fired: Mapping[str, Any] | None, findings: Sequence[Finding],
                 today: date) -> dict[str, str]:
    """The new last_fired map after notifying findings today."""
    history = {str(k): day.isoformat() for k, v in (last_fired or {}).items()
               if (day := _day(v)) is not None}
    for finding in findings: history[finding.id] = today.isoformat()
    return history

# --- Goals progress (05 §5.10; mappings mirror the console's HB-23b goal entries) -----------
def _mean(values: Iterable[Any]) -> float | None:
    numbers = [n for v in values if (n := _num(v)) is not None]
    return sum(numbers) / len(numbers) if numbers else None
def _metric_values(blocks: Mapping[str, Any], today: date) -> dict[str, float | None]:
    profile, training = _m(blocks.get("profile")), _m(blocks.get("training"))
    summaries, wellness = _rows(blocks, "summaries"), _rows(blocks, "wellness")
    workouts, bp, wearable = _rows(blocks, "workouts"), _rows(blocks, "bp"), _m(blocks.get("today_wearable"))
    weights = sorted(((_day(r.get("date")), _num(r.get("weight_kg"))) for r in _rows(blocks, "weight")),
                     key=lambda item: item[0] or date.min)
    weights = [(day, value) for day, value in weights if day is not None and value is not None]
    sessions = _num(training.get("sessions_7d"))
    if sessions is None and isinstance(blocks.get("workouts"), list):
        cutoff = today - timedelta(days=6)
        sessions = float(sum(1 for row in workouts
                             if (day := _day(row.get("date"))) is not None and cutoff <= day <= today))
    bp_values = [r.get("systolic") if r.get("systolic") is not None else r.get("bp_systolic")
                 for r in bp] + [r.get("bp_systolic") for r in wellness]
    return {"weight_kg": weights[-1][1] if weights else None,
            "protein_g_avg": _mean(r.get("protein_g") for r in summaries),
            "fiber_g_avg": _mean(r.get("fiber_g") for r in summaries),
            "steps_avg": _mean([r.get("steps") for r in summaries] + [wearable.get("steps")]),
            "sessions_per_week": sessions,
            "sleep_score_avg": _mean(r.get("sleep_score") for r in wellness),
            "bp_systolic_avg": _mean(bp_values), "custom": None,
            "profile_start_weight_kg": _num(profile.get("start_weight_kg")),
            "profile_goal_weight_kg": _num(profile.get("goal_weight_kg"))}
def _progress_pct(row: Mapping[str, Any], start: float | None, target: float | None,
                  current: float | None, today: date) -> float:
    if str(row.get("status") or "active") == "met": return 100.0
    if start is not None and target is not None and current is not None and target != start:
        return round(max(0.0, min(100.0, (current - start) / (target - start) * 100.0)), 1)
    start_on, target_on = _day(row.get("start_on")), _day(row.get("target_on"))
    if start_on is None or target_on is None: return 0.0
    if target_on <= start_on: pct = 100.0 if today >= target_on else 0.0
    else: pct = (today - start_on).days / (target_on - start_on).days * 100.0
    return round(max(0.0, min(100.0, pct)), 1)
def goal_entries(goals: Sequence[Any], blocks: Mapping[str, Any], today: date) -> list[dict[str, Any]]:
    """Goal rows enriched with computed current value, progress and linear projection."""
    values, entries = _metric_values(blocks, today), []
    for item in goals:
        row = item.model_dump(mode="json") if hasattr(item, "model_dump") else dict(item)
        start, target = _num(row.get("start_value")), _num(row.get("target_value"))
        if str(row.get("metric") or "") == "weight_kg":
            if start is None and values.get("profile_start_weight_kg") is not None:
                start = values["profile_start_weight_kg"]; row["start_value"] = start
            if target is None and values.get("profile_goal_weight_kg") is not None:
                target = values["profile_goal_weight_kg"]; row["target_value"] = target
        current = None if row.get("metric") == "custom" else values.get(str(row.get("metric")))
        row["current_value"] = round(current, 2) if current is not None else None
        row["progress_pct"] = _progress_pct(row, start, target, current, today)
        projection = _projection(row, today)
        if projection is not None:
            row["projected_on"] = projection["projected_on"].isoformat() if projection["projected_on"] else None
        entries.append(row)
    return entries

__all__ = [
    "COOLDOWN_DAYS", "ED_SUPPRESSED", "Finding", "MAX_FINDINGS", "RULE_ORDER",
    "SEVERITIES", "apply_cooldown", "bp_raised", "evaluate", "experiment_due",
    "fiber_target_from_principles", "fiber_under", "goal_at_risk", "goal_entries",
    "logging_gap", "protein_under", "record_fired", "select_findings", "sleep_debt",
    "sort_findings", "training_gap", "training_spike", "trend_off_target",
]
