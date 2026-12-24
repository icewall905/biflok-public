"""HG-06: detailed health report (port of n8n ``health-detailed-data-analysis``).
Deterministic Markdown analysis sections from HealthHub agent API data: Executive Summary,
Key Metrics, Menstrual Cycle Analysis, Sleep Analysis, Mood & Energy Patterns, Nutrition
Overview, Pain & Symptoms, Areas of Concern, Recommendations. No LLM, HTML email or SMTP.
Tracked-day metrics only; partial nutrition days are never averaged as low-intake days;
free text is untrusted, bounded and secret-scrubbed; output is capped below 06 §6.1's 12k.
"""
from __future__ import annotations
import asyncio
from datetime import date, timedelta
import html, json, math, re
from typing import Any, Mapping, Sequence
from ..hive.schema import contains_secret
from .client import HealthHubClient, HealthHubError
DEFAULT_DAYS, MAX_DAYS, MAX_REPORT_CHARS = 30, 90, 9_000
MOOD_RATINGS = {"great": 9.0, "good": 8.0, "okay": 6.0, "ok": 6.0, "meh": 4.0, "bad": 2.0, "awful": 1.0}
CRITICAL = frozenset({"unauthorized", "forbidden_person", "missing_scope", "unavailable", "rate_limited"})
DISCLAIMER = (
    "This report is a coaching summary of the data you logged, not a medical diagnosis or treatment "
    "advice. It does not replace a clinician; do not start, stop or change medication or supplements "
    "because of it. If something worries you or you feel unwell, contact your doctor. In Denmark you "
    "can call Livslinien on 70 201 201, or 112 in an emergency.")
CONTROL = re.compile(r"[\x00-\x1f\x7f]+")
def _num(v: Any) -> float | None:
    if isinstance(v, bool) or v is None: return None
    try: n = float(v)
    except (TypeError, ValueError): return None
    return n if math.isfinite(n) else None
def _day(v: Any) -> date | None:
    if isinstance(v, date): return v
    try: return date.fromisoformat(str(v)[:10]) if v else None
    except ValueError: return None
def _clean(v: Any, limit: int = 80) -> str:
    text = " ".join(html.escape(CONTROL.sub(" ", str(v or "")).strip()).split())
    return "[redacted]" if contains_secret(text) else text[:limit]
def _rows(resp: Any, key: str) -> list[dict[str, Any]]:
    raw = resp.get(key) if isinstance(resp, Mapping) else None
    return [dict(row) for row in raw if isinstance(row, Mapping)] if isinstance(raw, list) else []
def _list(v: Any) -> list[Any]: return list(v) if isinstance(v, list) else []
def _mean(xs: Sequence[float]) -> float | None: return sum(xs) / len(xs) if xs else None
def _corr(pairs: Sequence[tuple[float, float]]) -> float | None:
    if len(pairs) < 3: return None
    xs, ys = [p[0] for p in pairs], [p[1] for p in pairs]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    dx, dy = [x - mx for x in xs], [y - my for y in ys]
    denom = math.sqrt(sum(v * v for v in dx) * sum(v * v for v in dy))
    return max(-1.0, min(1.0, sum(a * b for a, b in zip(dx, dy)) / denom)) if denom else None
def _corr_text(r: float) -> str:
    return f"{'strong' if abs(r) >= .5 else 'moderate' if abs(r) >= .3 else 'weak'} {'positive' if r > 0 else 'negative'} (r = {r:.2f})"
def _trend_text(points: Sequence[tuple[str, float]], unit: str = "", decimals: int = 1) -> str | None:
    if len(points) < 4: return None
    ordered, half = sorted(points), len(points) // 2
    first, second = _mean([v for _, v in ordered[:half]]), _mean([v for _, v in ordered[-half:]])
    delta, threshold = second - first, (0.3 if unit == "h" else 0.5)
    direction = "improving" if delta > threshold else "declining" if delta < -threshold else "stable"
    return f"{direction} ({first:.{decimals}f}{unit} to {second:.{decimals}f}{unit})"
async def _fetch(awaitable: Any, default: Any) -> Any:
    try: return await awaitable
    except HealthHubError as error:
        if error.kind in CRITICAL: raise
        return default
async def _energy_windows(client: HealthHubClient, person: str | None, start: date, end: date) -> list[dict[str, Any]]:
    tasks, cursor = [], end
    while cursor >= start:
        window_start = max(start, cursor - timedelta(days=29))
        tasks.append(_fetch(client.lifehub_energy_list(days=(cursor - window_start).days + 1,
                                                       day=cursor.isoformat(), person=person), {}))
        cursor = window_start - timedelta(days=1)
    return list(await asyncio.gather(*tasks))
def _normalize(profile: Mapping[str, Any], responses: Sequence[Mapping[str, Any]], start: date, end: date) -> dict[str, Any]:
    summaries, wellness, moods, water, energy_resps, symptoms, cycle_resp = responses
    def inside(raw: Any) -> str | None:
        d = _day(raw)
        return d.isoformat() if d and start <= d <= end else None
    summary_rows = {k: row for row in _rows(summaries, "days") if (k := inside(row.get("date")))}
    sleep = {}
    for row in sorted(_rows(wellness, "wellness"), key=lambda r: str(r.get("date") or "")):
        key, minutes = inside(row.get("date")), _num(row.get("sleep_minutes"))
        hours = minutes / 60 if minutes and minutes > 0 else _num(row.get("sleep_hours"))
        if key and hours is not None and 0 < hours <= 24: sleep[key] = {"hours": hours, "score": _num(row.get("sleep_score"))}
    mood = {k: MOOD_RATINGS[m] for row in _rows(moods, "mood")
            if (k := inside(row.get("date"))) and (m := str(row.get("mood") or "").strip().casefold()) in MOOD_RATINGS}
    water_by_day = {k: n for row in _rows(water, "water")
                    if (k := inside(row.get("date"))) and (n := _num(row.get("water_intake_ml"))) and n > 0}
    energy_events: dict[str, list[dict[str, Any]]] = {}
    for response in energy_resps:
        for row in _rows(response, "energy_events"):
            if key := inside(row.get("date")): energy_events.setdefault(key, []).append(row)
    energy, pain, crash_days = {}, {}, []
    for key, events in energy_events.items():
        levels = [n for e in events if (n := _num(e.get("energy_level"))) is not None and 1 <= n <= 10]
        if levels: energy[key] = _mean(levels) or 0.0
        pains = [n for e in events if (n := _num(e.get("pain_level"))) is not None and 1 <= n <= 10]
        if pains: pain[key] = _mean(pains) or 0.0
        if any(e.get("had_crash") is True or (_num(e.get("crash_severity")) or 0) > 0 for e in events): crash_days.append(key)
    symptom_rows, seen = [], set()
    for row in sorted(_rows(symptoms, "symptoms"), key=lambda r: str(r.get("onset_at") or "")):
        key = inside(row.get("onset_at"))
        name, severity = _clean(row.get("symptom"), 80), _num(row.get("severity"))
        if key and name and (key, name, severity) not in seen:
            seen.add((key, name, severity)); symptom_rows.append({"date": key, "symptom": name, "severity": severity})
    cycle = cycle_resp.get("cycle") if isinstance(cycle_resp, Mapping) else None
    if not isinstance(cycle, Mapping) or cycle.get("status") == "not_applicable" or cycle_resp.get("status") == "not_applicable":
        cycle = {}
    cycle, period_logs, seen_logs = dict(cycle), [], set()
    def add_log(row: Any, fallback: date | None = None) -> None:
        if not isinstance(row, Mapping): return
        d = _day(row.get("date") or row.get("day")) or fallback
        if d is None or not start <= d <= end: return
        flow = _clean(row.get("flow_intensity") or row.get("flow") or "", 30)
        syms = [n for item in _list(row.get("symptoms")) if (n := _clean(item, 60))]
        sig = (d.isoformat(), flow, "|".join(syms))
        if sig in seen_logs: return
        seen_logs.add(sig); period_logs.append({"date": d.isoformat(), "flow": flow, "symptoms": syms})
    for row in _list(cycle.get("recent_logs")): add_log(row)
    for row in _list(cycle_resp.get("logs_that_day")): add_log(row, _day(cycle.get("today")))
    period_days = {log["date"] for log in period_logs}
    for row in _list(cycle.get("recent_periods")):
        if isinstance(row, Mapping) and (start_day := _day(row.get("start"))):
            for offset in range(int(min(max(_num(row.get("days")) or 1, 1), 15))):
                key = (start_day + timedelta(days=offset)).isoformat()
                if start.isoformat() <= key <= end.isoformat(): period_days.add(key)
    if (last_start := _day(cycle.get("last_period_start"))) and start <= last_start <= end: period_days.add(last_start.isoformat())
    period_logs.sort(key=lambda log: (log["date"], log["flow"]))
    complete, partial, protein, fiber, med, entries, targets, floors = {}, [], [], [], [], [], [], []
    for key in sorted(summary_rows):
        row = summary_rows[key]
        if (t := _num(row.get("kcal_target"))) is not None: targets.append((key, t))
        if (f := _num(row.get("protein_floor_g"))) is not None: floors.append((key, f))
        if row.get("partial") is True: partial.append(key); continue
        kcal = _num(row.get("kcal_in"))
        if kcal is None or kcal <= 0: continue
        complete[key] = kcal
        for val, bucket in ((_num(row.get("protein_g")), protein), (_num(row.get("fiber_g")), fiber),
                            (_num(row.get("med_score")), med), (_num(row.get("entries")), entries)):
            if val is not None and val >= 0: bucket.append(val)
    tracked = (set(sleep) | set(mood) | set(energy) | set(water_by_day) | set(complete) | set(pain)
               | set(partial) | set(period_days) | {item["date"] for item in symptom_rows})
    return {"display_name": _clean(profile.get("display_name"), 80), "start": start, "end": end,
            "sleep": sleep, "mood": mood, "water": water_by_day, "energy": energy, "pain": pain,
            "crash_days": sorted(set(crash_days)), "symptoms": symptom_rows, "cycle": cycle,
            "period_logs": period_logs, "period_days": period_days, "complete_kcal": complete,
            "partial_days": sorted(partial), "protein": _mean(protein), "fiber": _mean(fiber),
            "med_score": _mean(med), "entries": _mean(entries),
            "target": targets[-1][1] if targets else _num(profile.get("kcal_target")), "floor": floors[-1][1] if floors else _num(profile.get("protein_floor_g")), "tracked": tracked}
def _stats(data: Mapping[str, Any], days: int) -> dict[str, Any]:
    sleep_hours = {key: row["hours"] for key, row in data["sleep"].items()}
    return {"days": days, "tracked_count": len(data["tracked"]), "sleep_hours": sleep_hours,
            "sleep": _mean(list(sleep_hours.values())), "mood": _mean(list(data["mood"].values())), "energy": _mean(list(data["energy"].values())),
            "kcal": _mean(list(data["complete_kcal"].values())), "water": _mean(list(data["water"].values())), "pain": _mean(list(data["pain"].values()))}
def _sleep_section(data: Mapping[str, Any], stats: Mapping[str, Any]) -> str:
    sleep = data["sleep"]
    if not sleep: return "## Sleep Analysis\n\nNo sleep data was logged during this period."
    ordered = sorted(sleep.items()); hours = {key: row["hours"] for key, row in ordered}
    best = max(ordered, key=lambda item: (item[1]["hours"], item[0]))
    worst = min(ordered, key=lambda item: (item[1]["hours"], item[0]))
    short7 = [k for k, v in hours.items() if v < 7]; short6 = [k for k, v in hours.items() if v < 6]
    lines = ["## Sleep Analysis", "",
             f"Average sleep was {stats['sleep']:.1f}h across {len(sleep)} tracked nights "
             f"(best: {best[0]} at {best[1]['hours']:.1f}h; lowest: {worst[0]} at {worst[1]['hours']:.1f}h)."]
    scores = [(k, row["score"]) for k, row in ordered if row.get("score") is not None]
    if scores:
        trend = _trend_text(scores, decimals=0)
        lines.append(f"Sleep score averaged {_mean([v for _, v in scores]):.0f} on {len(scores)} nights" + (f" and was {trend}." if trend else "."))
    lines.append(f"Nights under 7h: {len(short7)}" + (f" ({', '.join(short7)})" if short7 else "")
                 + f"; nights under 6h: {len(short6)}" + (f" ({', '.join(short6)})" if short6 else "") + ".")
    if trend := _trend_text(list(hours.items()), unit="h"): lines.append(f"The sleep trend over the period was {trend}.")
    short, ok = [], []
    for key, value in hours.items():
        if (e := data["energy"].get((date.fromisoformat(key) + timedelta(days=1)).isoformat())) is not None:
            (ok if value >= 7 else short).append(e)
    if short or ok:
        parts = ([f"{_mean(ok):.1f}/10 after nights of 7h or more ({len(ok)} days)"] if ok else []) \
            + ([f"{_mean(short):.1f}/10 after nights under 7h ({len(short)} days)"] if short else [])
        lines.append("Next-day energy averaged " + " and ".join(parts)
                     + ". This is a pattern in the logged data, not proof of cause.")
    else: lines.append("Not enough paired sleep and next-day energy days to compare.")
    return "\n".join(lines)
def _cycle_section(data: Mapping[str, Any]) -> str:
    lines, cycle, logs, days = ["## Menstrual Cycle Analysis", ""], data["cycle"], data["period_logs"], data["period_days"]
    if not logs and not days:
        return "\n".join(lines + ["No menstrual cycle data was logged during this period."])
    overview = [f"{label}: {_clean(cycle.get(key), 40)}" for key, label in
                (("phase", "phase"), ("cycle_day", "cycle day"), ("last_period_start", "last logged period start"),
                 ("avg_cycle_length", "average cycle length"), ("avg_period_length", "average period length"))
                if cycle.get(key) not in (None, "")]
    if days:
        shown = sorted(days)
        overview.append(f"period days in range: {', '.join(shown[:10])}" + (f" and {len(shown) - 10} more" if len(shown) > 10 else ""))
    lines += ["### Cycle Overview", "", ("; ".join(overview) + ".") if overview else "Cycle logs were present but no cycle summary was available.", ""]
    flows = [f"{log['date']}: {log['flow'] or 'flow not recorded'}" for log in logs]
    if flows:
        distinct = sorted({log["flow"] for log in logs if log["flow"]})
        line = "Flow by day: " + "; ".join(flows[:12]) + (f"; and {len(flows) - 12} more days" if len(flows) > 12 else "") + "."
        if len(distinct) > 1: line += f" Flow intensity varied across logged days ({', '.join(distinct)})."
        elif distinct: line += f" Logged flow intensity was consistently {distinct[0]}."
    else: line = "No period flow logs were recorded during this period." if days else "No period flow was recorded."
    lines += ["### Flow Pattern", "", line, ""]
    p_mood = [data["mood"][k] for k in days if k in data["mood"]]; o_mood = [v for k, v in data["mood"].items() if k not in days]
    p_energy = [data["energy"][k] for k in days if k in data["energy"]]; o_energy = [v for k, v in data["energy"].items() if k not in days]
    parts = []
    if p_mood and o_mood:
        parts.append(f"mood averaged {_mean(p_mood):.1f}/10 on period days ({len(p_mood)}) vs {_mean(o_mood):.1f}/10 on other tracked days ({len(o_mood)})")
    if p_energy and o_energy:
        parts.append(f"energy averaged {_mean(p_energy):.1f}/10 on period days ({len(p_energy)}) vs {_mean(o_energy):.1f}/10 on other tracked days ({len(o_energy)})")
    lines += ["### Cycle-Mood-Energy Correlation", "",
              ("On logged period days, " + "; ".join(parts) + ".") if parts
              else "Not enough mood or energy data on period days to compare.", ""]
    names = sorted({n for log in logs for n in log["symptoms"]} | {r["symptom"] for r in data["symptoms"] if r["date"] in days})
    text = ("Symptoms logged during period days: " + ", ".join(names[:15]) + "." if names else "No symptoms were logged during period days.")
    if pain := [f"{k}: {data['pain'][k]:.1f}/10" for k in sorted(days) if k in data["pain"]]:
        text += " Pain logged on period days: " + ", ".join(pain[:8]) + "."
    return "\n".join(lines + ["### Symptoms During Cycle", "", text])
def _mood_energy_section(data: Mapping[str, Any], stats: Mapping[str, Any]) -> str:
    mood, energy = data["mood"], data["energy"]
    if not mood and not energy: return "## Mood & Energy Patterns\n\nNo mood or energy data was logged during this period."
    mood_pairs, energy_pairs = sorted(mood.items()), sorted(energy.items()); pairs = [(mood[k], energy[k]) for k in mood if k in energy]
    sleep_pairs = [(row["hours"], energy[nxt]) for k, row in data["sleep"].items()
                   if (nxt := (date.fromisoformat(k) + timedelta(days=1)).isoformat()) in energy]
    pain_pairs = [(data["pain"][k], energy[k]) for k in data["pain"] if k in energy]
    candidates = []
    for name, values in (("mood and energy on the same day", pairs), ("sleep and next-day energy", sleep_pairs),
                         ("pain and energy on the same day", pain_pairs)):
        if (value := _corr(values)) is not None: candidates.append((abs(value), name, value, len(values)))
    if candidates:
        _, name, value, count = max(candidates, key=lambda item: item[0])
        pattern = f"{name.capitalize()} showed a {_corr_text(value)} across {count} paired days. Correlation is descriptive, not proof of cause."
    else: pattern = "Not enough overlapping days to identify a clear mood/energy pattern."
    lines = ["## Mood & Energy Patterns", "", f"> **Key Pattern:** {pattern}", ""]
    if mood_pairs:
        high, low = max(mood_pairs, key=lambda i: (i[1], i[0])), min(mood_pairs, key=lambda i: (i[1], i[0]))
        text = f"Mood averaged {stats['mood']:.1f}/10 across {len(mood_pairs)} tracked days; highest {high[1]:.1f} on {high[0]}, lowest {low[1]:.1f} on {low[0]}."
        lines.append(text + (f" Trend: {trend}." if (trend := _trend_text(mood_pairs)) else ""))
    if energy_pairs:
        high, low = max(energy_pairs, key=lambda i: (i[1], i[0])), min(energy_pairs, key=lambda i: (i[1], i[0]))
        text = f"Energy averaged {stats['energy']:.1f}/10 across {len(energy_pairs)} tracked days; highest {high[1]:.1f} on {high[0]}, lowest {low[1]:.1f} on {low[0]}."
        if trend := _trend_text(energy_pairs): text += f" Trend: {trend}."
        if data["crash_days"]:
            text += f" Crash/PEM events were logged on {len(data['crash_days'])} day(s) ({', '.join(data['crash_days'][:5])})."
        lines.append(text)
    return "\n".join(lines)
def _nutrition_section(data: Mapping[str, Any], stats: Mapping[str, Any]) -> str:
    complete, partial = data["complete_kcal"], data["partial_days"]
    if not complete and not partial: return "## Nutrition Overview\n\nNo nutrition data was logged during this period."
    if not complete:
        return ("## Nutrition Overview\n\n" f"No complete nutrition day was logged ({len(partial)} partial day(s) are incomplete "
                "records and are not treated as low-intake days).")
    values = list(complete.values())
    text = (f"{len(complete)} of {stats['days']} days had a complete nutrition log, averaging {stats['kcal']:.0f} kcal "
            f"(range {min(values):.0f}-{max(values):.0f} kcal) on complete days.")
    if (target := data.get("target")) is not None and target > 0:
        text += f" The logged target was {target:.0f} kcal; {sum(1 for v in values if v < target)} day(s) were below it and {sum(1 for v in values if v > target)} above it."
    lines = ["## Nutrition Overview", "", text]
    macros = []
    if data.get("protein") is not None:
        macros.append(f"protein averaged {data['protein']:.0f} g"
                      + (f" against a floor of {data['floor']:.0f} g" if data.get("floor") is not None else ""))
    if data.get("fiber") is not None: macros.append(f"fibre averaged {data['fiber']:.1f} g")
    if macros: lines.append("On complete days, " + "; ".join(macros) + ".")
    lines.append(f"Mediterranean-style meal score averaged {data['med_score']:.1f} on complete days."
                 if data.get("med_score") is not None else "A Mediterranean-style meal score was not recorded.")
    if data.get("entries") is not None: lines.append(f"Average food entries per complete day: {data['entries']:.1f}.")
    gaps = f"Tracking gaps: {stats['days'] - len(complete)} day(s) had no complete log"
    if partial: gaps += f" (partial days, excluded from averages: {', '.join(partial[:8])}" + (f" and {len(partial) - 8} more" if len(partial) > 8 else "") + ")"
    return "\n".join(lines + [gaps + "."])
def _pain_section(data: Mapping[str, Any], stats: Mapping[str, Any]) -> str:
    pain, symptoms = data["pain"], data["symptoms"]
    if not pain and not symptoms: return "## Pain & Symptoms\n\nNo pain or symptom data was logged during this period."
    lines = ["## Pain & Symptoms", ""]
    if pain:
        pairs = sorted(pain.items()); high = max(pairs, key=lambda i: (i[1], i[0])); high_days = [k for k, v in pairs if v >= 4]
        text = f"Pain averaged {stats['pain']:.1f}/10 across {len(pairs)} tracked days, with a highest daily average of {high[1]:.1f}/10 on {high[0]}."
        if high_days:
            top = ", ".join(f"{k} ({v:.1f}/10)" for k, v in sorted(pairs, key=lambda i: (-i[1], i[0]))[:5])
            text += f" Days at 4+/10: {len(high_days)} (highest: {top})."
        lines.append(text + (f" Trend: {trend}." if (trend := _trend_text(pairs)) else ""))
    if symptoms:
        names = sorted({row["symptom"] for row in symptoms})
        latest = ", ".join(f"{r['date']} {r['symptom']}" + (f" ({r['severity']:.0f})" if r["severity"] is not None else "") for r in symptoms[-5:])
        lines.append(f"{len(symptoms)} symptom log(s) across {len(names)} symptom(s): {', '.join(names[:12])}. Latest: {latest}.")
    if pain:
        short, ok = [], []
        for key, row in data["sleep"].items():
            nxt = (date.fromisoformat(key) + timedelta(days=1)).isoformat()
            if nxt in pain: (ok if row["hours"] >= 7 else short).append(pain[nxt])
        lines.append(f"Pain averaged {_mean(short):.1f}/10 on days after short sleep (<7h) vs {_mean(ok):.1f}/10 after 7h+; "
                     "this is a pattern, not a cause." if short and ok else "Not enough overlapping sleep and pain days to suggest a trigger.")
    return "\n".join(lines)
def _concerns(data: Mapping[str, Any], stats: Mapping[str, Any]) -> list[str]:
    out, sleep, water, complete, partial = [], data["sleep"], data["water"], data["complete_kcal"], data["partial_days"]
    if sleep:
        short6 = [k for k, v in sorted(stats["sleep_hours"].items()) if v < 6]
        if stats["sleep"] < 7 or short6:
            out.append(f"Sleep: average {stats['sleep']:.1f}h" + (f", with {len(short6)} night(s) under 6h ({', '.join(short6)})" if short6 else "") + ".")
        scores = [row["score"] for row in sleep.values() if row.get("score") is not None]
        if scores and (_mean(scores) or 100) < 60: out.append(f"Sleep quality: average sleep score {_mean(scores):.0f} is low.")
    if water and stats["water"] < 1500:
        out.append(f"Hydration: average {stats['water']:.0f} ml/day, under 1500 ml on {sum(1 for v in water.values() if v < 1500)} of {len(water)} tracked days.")
    elif not water: out.append("Hydration: no water intake was logged during this period.")
    if len(complete) * 2 < stats["days"]:
        out.append(f"Nutrition tracking: only {len(complete)} of {stats['days']} days had a complete food log ({len(partial)} partial).")
    elif partial or len(complete) < stats["days"]:
        out.append(f"Nutrition tracking: {len(complete)} of {stats['days']} days had a complete log ({len(partial)} partial, {max(0, stats['days'] - len(complete) - len(partial))} missing).")
    if data["pain"]:
        pain_days = sum(1 for v in data["pain"].values() if v >= 4); highest = max(data["pain"].values())
        if pain_days >= 2 or highest >= 7:
            out.append(f"Pain: {pain_days} day(s) at 4+/10 and a highest daily average of {highest:.1f}/10.")
    if data["mood"] and stats["mood"] <= 4: out.append(f"Mood: average {stats['mood']:.1f}/10 across {len(data['mood'])} tracked days.")
    if data["energy"] and stats["energy"] <= 4: out.append(f"Energy: average {stats['energy']:.1f}/10 across {len(data['energy'])} tracked days.")
    if data["crash_days"]: out.append(f"Energy crashes/PEM: logged on {len(data['crash_days'])} day(s) ({', '.join(data['crash_days'][:5])}).")
    return out
def _recommendations(data: Mapping[str, Any], stats: Mapping[str, Any]) -> list[str]:
    recs: list[str] = []
    sleep = stats.get("sleep")
    if sleep is not None:
        short = sum(1 for v in stats["sleep_hours"].values() if v < 6)
        recs.append(f"Protect a consistent sleep window and aim for 7-9 hours; your average was {sleep:.1f}h and short nights were logged on {short} day(s)."
                    if sleep < 7 or short else f"Keep your sleep routine steady; you averaged {sleep:.1f}h across {len(data['sleep'])} tracked nights.")
    water = stats.get("water")
    if water is not None and water < 1500:
        recs.append(f"Log water through the day and aim for about 1.5-2 litres unless a clinician advised otherwise; your tracked average was {water:.0f} ml.")
    elif water is not None: recs.append(f"Keep your hydration routine steady; your tracked average was {water:.0f} ml/day.")
    else: recs.append("Start logging water with meals so hydration can be reviewed next time.")
    complete = len(data["complete_kcal"])
    if complete < stats["days"] and (data["partial_days"] or not complete):
        recs.append(f"Log complete meals (including ingredients and portions) on more days; only {complete} of {stats['days']} days were complete and partial days are excluded from averages.")
    elif complete:
        protein = f"protein {data['protein']:.0f} g" if data.get("protein") is not None else "no protein total recorded"
        recs.append(f"Keep meal logging complete and consistent; your {complete} complete days averaged {stats['kcal']:.0f} kcal with {protein}.")
    if data["pain"] or data["crash_days"] or (data["energy"] and stats["energy"] <= 5):
        recs.append("Plan around pain and energy: choose gentle movement on better days, allow recovery on high-pain or crash days, and discuss persistent symptoms with your clinician.")
    elif data["mood"] and data["energy"]:
        recs.append(f"Keep logging mood, energy and pain daily; mood averaged {stats['mood']:.1f}/10 and energy {stats['energy']:.1f}/10 on tracked days.")
    else: recs.append("Keep logging mood, energy and pain daily so the next report can spot patterns.")
    if data["period_logs"] or data["period_days"]: recs.append("Continue logging flow, symptoms and mood on period days so cycle patterns stay visible.")
    for item in ("Review this report with your coach or clinician if you have questions about any number or symptom.",
                 "Re-run this report after logging a few more days for a clearer picture.",
                 "Keep tracking the signals that matter to you: sleep, mood, energy, water and symptoms."):
        if len(recs) >= 5: break
        recs.append(item)
    return recs[:5]
def _executive_summary(data: Mapping[str, Any], stats: Mapping[str, Any], concerns: list[str], recs: list[str]) -> str:
    bits = []
    if stats["sleep"] is not None: bits.append(f"sleep {stats['sleep']:.1f}h across {len(data['sleep'])} nights")
    if stats["mood"] is not None: bits.append(f"mood {stats['mood']:.1f}/10 across {len(data['mood'])} days")
    if stats["energy"] is not None: bits.append(f"energy {stats['energy']:.1f}/10 across {len(data['energy'])} days")
    if stats["kcal"] is not None: bits.append(f"nutrition {stats['kcal']:.0f} kcal across {len(data['complete_kcal'])} complete day(s)")
    if stats["water"] is not None: bits.append(f"water {stats['water']:.0f} ml across {len(data['water'])} day(s)")
    if stats["pain"] is not None: bits.append(f"pain {stats['pain']:.1f}/10 across {len(data['pain'])} day(s)")
    if data["symptoms"]: bits.append(f"{len(data['symptoms'])} symptom log(s)")
    if data["partial_days"]: bits.append(f"partial nutrition log(s) on {len(data['partial_days'])} day(s), excluded from averages")
    if not bits and stats["tracked_count"]:
        bits.append(f"cycle data on {len(data['period_days'])} period day(s)" if (data["period_logs"] or data["period_days"]) else "tracked health data")
    first = (f"Over the last {stats['days']} days, {stats['tracked_count']} day(s) had logged data: " + ", ".join(bits) + "."
             if stats["tracked_count"] and bits else f"No health data was logged in the last {stats['days']} days.")
    second = f"The main areas to watch are: {concerns[0]}" if concerns else "No clear warning pattern stood out in the logged data."
    if data["period_logs"] or data["period_days"]:
        third = f"Cycle data was logged on {len(data['period_days'])} period day(s) in this range" + (f", with {len(data['period_logs'])} flow log(s)." if data["period_logs"] else ".")
    else: third = "No menstrual cycle data was logged during this period."
    fourth = f"Next step: {recs[0]}" if recs else ""
    return " ".join(p for p in (first, second, third, fourth) if p)
def render_report(data: Mapping[str, Any], days: int) -> str:
    stats = _stats(data, days)
    concerns, recs = _concerns(data, stats), _recommendations(data, stats)
    start, end = data["start"], data["end"]
    def value(number: float | None, pattern: str, suffix: str = "") -> str: return f"{number:{pattern}}{suffix}" if number is not None else "not tracked"
    metrics = [("Avg Sleep", value(stats["sleep"], ".1f", "h"), len(data["sleep"])), ("Avg Mood", value(stats["mood"], ".1f", "/10"), len(data["mood"])),
               ("Avg Energy", value(stats["energy"], ".1f", "/10"), len(data["energy"])), ("Avg Calories", value(stats["kcal"], ".0f", " kcal"), len(data["complete_kcal"])),
               ("Avg Water", value(stats["water"], ".0f", " ml"), len(data["water"])), ("Days Tracked", f"{stats['tracked_count']} of {days}", stats["tracked_count"])]
    lines = ["# Health Analysis Report", "", f"**Period:** {start.isoformat()} to {end.isoformat()} ({days} days)"]
    if data["display_name"]: lines.append(f"**For:** {data['display_name']}")
    lines += ["", "## Executive Summary", "", _executive_summary(data, stats, concerns, recs), "",
              "## Key Metrics", "", "| Metric | Value | Days tracked |", "| --- | --- | --- |"]
    lines += [f"| {n} | {v} | {c} / {days} |" for n, v, c in metrics]
    lines += ["", f"Period logs in range: {len(data['period_logs'])}; partial nutrition days: {len(data['partial_days'])}."]
    sections = ["\n".join(lines), _cycle_section(data), _sleep_section(data, stats),
                _mood_energy_section(data, stats), _nutrition_section(data, stats), _pain_section(data, stats),
                "## Areas of Concern\n\n" + ("\n".join(f"- {item}" for item in concerns)
                                             if concerns else "No clear warning patterns stood out in the logged data."),
                "## Recommendations\n\n" + "\n".join(f"{i}. {item}" for i, item in enumerate(recs, 1))]
    footer = "\n\n---\n\n" + DISCLAIMER + f"\n\n_Generated by Biflok Health on {end.isoformat()}._\n"
    marker, body = "\n\n… (report shortened to fit)", "\n\n".join(sections)
    room = MAX_REPORT_CHARS - len(json.dumps(footer, ensure_ascii=True)) - len(marker) - 10
    if len(body) > room or len(json.dumps(body, ensure_ascii=True)) > room:
        lo, hi = 0, min(len(body), room)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if len(json.dumps(body[:mid], ensure_ascii=True)) <= room: lo = mid
            else: hi = mid - 1
        cut = body[:lo].rstrip(); newline = cut.rfind("\n")
        body = (cut[:newline] if newline > lo // 2 else cut).rstrip() + marker
    return body + footer
async def generate_report(client: HealthHubClient, *, person: str | None = None,
                          days: int = DEFAULT_DAYS, end_day: date | None = None) -> dict[str, Any]:
    """Build one person's detailed Markdown report from their HealthHub data."""
    if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= MAX_DAYS: raise ValueError(f"days must be between 1 and {MAX_DAYS}")
    end = end_day or date.today(); start = end - timedelta(days=days - 1)
    date_from, date_to, limit = start.isoformat(), end.isoformat(), min(max(days, 30), 100)
    profile, summaries, wellness, moods, water, energy, symptoms, cycle = await asyncio.gather(
        _fetch(client.get_profile(person=person), {}),
        _fetch(client.get_daily_summaries(date_from=date_from, date_to=date_to, person=person), {}),
        _fetch(client.get_wellness(date_from=date_from, date_to=date_to, person=person), {}),
        _fetch(client.lifehub_mood_list(limit=limit, person=person), {}),
        _fetch(client.lifehub_water_list(limit=limit, person=person), {}),
        _energy_windows(client, person, start, end),
        _fetch(client.lifehub_symptom_list(limit=min(max(days, 50), 100), person=person), {}),
        _fetch(client.get_cycle(person=person), {}))
    data = _normalize(profile if isinstance(profile, Mapping) else {}, [
        summaries if isinstance(summaries, Mapping) else {}, wellness if isinstance(wellness, Mapping) else {},
        moods if isinstance(moods, Mapping) else {}, water if isinstance(water, Mapping) else {},
        [e for e in energy if isinstance(e, Mapping)], symptoms if isinstance(symptoms, Mapping) else {},
        cycle if isinstance(cycle, Mapping) else {}], start, end)
    return {"report_md": render_report(data, days), "days": days, "date_from": date_from,
            "date_to": date_to, "days_with_data": len(data["tracked"])}
