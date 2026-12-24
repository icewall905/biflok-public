"""The built-in principle library, its seeding, rendering and eating-disorder safety (HB-12).

04 §4.4 defines the built-in packs with fixed ids; :data:`BUILTINS` holds all thirteen of them
with their rules, targets, sources (name + URL, no copied text) and, for ``mediterranean``, the
``med_score`` meal rubric ported from the n8n coach (chat_system.txt "MEDITERRANEAN IS THE
PATTERN"). ``anti-inflammatory`` (HG-13) ports the n8n shopping-agent's Hashimoto's PRIORITIZE
and AVOID food lists from ``reference/n8n-live/extra_shopping_agent.txt``; it is food-first
support, not treatment, for autoimmune thyroid conditions.

Seeding (:func:`seed_builtins`) upserts every built-in through
:func:`biflok.health.store.seed_builtin_principles` (store.py owns every health_* SQL). Code wins over a stored built-in
only when that row is untouched by this revision of the library: ``seeded_rev IS NULL``
(the minimal ``mediterranean`` stub HB-03's ``ensure_profile`` used to insert) or older
than :data:`SEED_REV`. Built-ins are read-only through the console, so "untouched" is the
seed revision alone. Custom packs are never matched (``kind = 'builtin'`` guard).

:func:`render` writes the principles block of the prompt: the fixed precedence line first,
then the active packs in order — deterministic and at most :data:`RENDER_BUDGET` chars, so
``guide`` rules of the lowest pack drop first when it is over budget.

Eating-disorder safety (07 §7.1): a ``condition`` or ``note`` fact naming an eating
disorder (Danish + English keywords below) blocks ``time-restricted``; so does a diabetes
condition (04 §4.4). Fact text is untrusted (07 §7.3): it is only matched against the
keyword lists, never echoed into messages, format strings, SQL or logs; this module logs
nothing.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from .models import (
    MAX_ACTIVE_PRINCIPLES, ActivePrincipleInput, HealthFact, HealthPrinciple, PersonPrinciple,
    PrincipleRule, PrincipleSource,
)

SEED_REV = 2  # bump when BUILTINS change; untouched built-in rows are then rewritten
RENDER_BUDGET = 6000  # 04 §4.4: the principles block is at most 6 000 chars
TIME_RESTRICTED = "time-restricted"
PRECEDENCE = ("Precedence: Safety rules > clinician advice you recorded > allergies and "
              "intolerances > active principles in order (firm before guide) > preferences. "
              "When two active principles conflict, name the conflict once and follow the "
              "higher one.")
KCAL_FLOOR_FIRM = ("Firm: never suggest an intake below BMR x 1.1, and never below 1500 kcal "
                   "(men) / 1300 kcal (women); no fasting windows, no skipped meals.")

# 07 §7.1: Danish + English. Matched case-insensitively as substrings of title + detail.
EATING_DISORDER_KEYWORDS = (
    "eating disorder", "anorexia", "anorexic", "bulimia", "bulimic", "binge eating",
    "binge-eating", "arfid", "orthorexia", "osfed", "ednos",
    "spiseforstyrrelse", "anoreksi", "anorektisk", "bulimi", "bulimisk", "tvangsoverspisning",
    "overspisningsforstyrrelse", "ortoreksi",
)
DIABETES_KEYWORDS = ("diabetes", "diabetic", "diabetiker", "sukkersyge")

_KIND_LABEL = {"do": "Do", "avoid": "Avoid", "target": "Target", "measure": "Measure"}


class PrincipleRefused(ValueError):
    """The active set breaks a safety rule; the message is fixed text, never fact content."""


def _rule(pid: str, n: int, kind: str, weight: int, body: str) -> PrincipleRule:
    return PrincipleRule.model_validate(
        {"id": f"{pid}-{n}", "text": body, "kind": kind, "weight": weight})


def _pack(pid: str, title: str, category: str, summary: str,
          rules: Sequence[tuple[str, int, str]], targets: Mapping[str, float],
          sources: Sequence[tuple[str, str]],
          scoring: dict[str, Any] | None = None) -> HealthPrinciple:
    return HealthPrinciple.model_validate({
        "id": pid, "kind": "builtin", "title": title, "summary": summary, "category": category,
        "rules": [_rule(pid, i, k, w, t) for i, (k, w, t) in enumerate(rules, 1)],
        "targets": dict(targets), "scoring": scoring, "seeded_rev": SEED_REV,
        "sources": [PrincipleSource(title=s, url=u) for s, u in sources],
    })


# med_score (0-10) as the n8n coach scored meals: the Mediterranean plate, points add up to 10.
MED_SCORE: dict[str, Any] = {
    "field": "med_score", "scale": [0, 10],
    "criteria": [
        {"points": 2, "text": "A protein anchor: fish or seafood, legumes, eggs, Greek yoghurt "
                              "or kefir, poultry in moderation."},
        {"points": 2, "text": "Two or more fibre/colour plants (one plant: 1 point)."},
        {"points": 1, "text": "Carbs, if any, are smart: whole grains, legumes, potatoes with skin."},
        {"points": 2, "text": "Extra virgin olive oil is the main added fat."},
        {"points": 1, "text": "Herbs, lemon, olives, nuts, seeds or a yoghurt-based sauce."},
        {"points": 2, "text": "No red or processed meat, deep-fried food, sweets or a "
                              "refined-carb-heavy plate (one such item: 1 point)."},
    ],
    "notes": "Score the meal as logged, never moralise; patterns over perfection.",
}

BUILTINS: tuple[HealthPrinciple, ...] = (
    _pack("mediterranean", "Mediterranean pattern", "diet",
          "Anchor food advice in a Mediterranean pattern and in the numbers - both, never one "
          "instead of the other.",
          [("do", 3, "Build the plate: one protein anchor + two fibre/colour plants + an optional "
                     "smart carb + extra virgin olive oil + herbs, lemon, olives or a yoghurt sauce."),
           ("do", 3, "Protein anchors: fish and seafood, legumes, eggs, Greek yoghurt or kefir, "
                     "poultry in moderation."),
           ("do", 2, "Lean on legumes, fish, leafy greens, tomatoes, peppers, brassicas, nuts, "
                     "seeds, whole grains, fruit, fermented foods and extra virgin olive oil."),
           ("avoid", 2, "Keep red and processed meat, deep-fried food, sweets and refined-carb-"
                        "heavy meals with little protein or fibre occasional rather than daily."),
           ("measure", 3, "Score every logged meal 0-10 for Mediterranean adherence in med_score."),
           ("do", 2, "Search the knowledge base before any substantive nutrition answer; "
                     "synthesise it into practical advice, never quotes or retrieval talk."),
           ("avoid", 3, "Never moralise about food: no detox framing, no crash deficits, no "
                        "fear-mongering, never recommend starting alcohol."),
           ("target", 1, "Patterns over perfection: judge the week, not one meal.")],
          {}, [("PREDIMED trial (N Engl J Med 2018)", "https://www.nejm.org/doi/full/10.1056/NEJMoa1800389"),
               ("Oldways Mediterranean Diet Pyramid", "https://oldwayspt.org/resources/oldways-mediterranean-diet-pyramid/")],
          MED_SCORE),
    _pack("dash", "DASH (blood-pressure friendly)", "heart",
          "Dietary Approaches to Stop Hypertension: less sodium, more potassium-rich foods.",
          [("target", 3, "Sodium at most 2300 mg a day; 1500 mg when the person sets this pack firm."),
           ("do", 3, "Potassium-rich foods daily: vegetables, fruit, beans, potatoes, yoghurt."),
           ("do", 2, "Choose low-fat dairy, 2-3 servings a day."),
           ("avoid", 2, "Limit saturated fat: fatty meat, full-fat cheese, butter, coconut oil."),
           ("avoid", 2, "Flag salty processed food: bread, cured meat, ready meals, stock cubes."),
           ("do", 1, "Whole grains and nuts, seeds or legumes most days."),
           ("measure", 1, "Tie progress to home blood-pressure averages, never one reading.")],
          {"sodium_mg_max": 2300}, [("NHLBI: DASH Eating Plan", "https://www.nhlbi.nih.gov/education/dash-eating-plan")]),
    _pack("nordic", "New Nordic diet", "diet",
          "Seasonal Nordic foods: whole grains, root vegetables, berries, fish and rapeseed oil.",
          [("do", 3, "Whole grains daily: rye bread, oats, barley."),
           ("do", 2, "Root vegetables, cabbages and legumes as the vegetable base."),
           ("do", 2, "Berries and Nordic fruit (apples, pears) instead of sweets."),
           ("do", 2, "Fish and seafood two to three times a week."),
           ("do", 2, "Rapeseed oil as the everyday cooking fat."),
           ("do", 1, "Prefer seasonal, local and wild produce when practical."),
           ("avoid", 1, "Less red and processed meat; more plants and fish instead.")],
          {}, [("Nordic Nutrition Recommendations 2023", "https://www.norden.org/en/publication/nordic-nutrition-recommendations-2023")]),
    _pack("high-protein", "High-protein satiety", "diet",
          "Enough protein to protect muscle and keep hunger quiet while losing weight.",
          [("target", 3, "Daily protein at least 1.6 g per kg goal weight (HealthHub's protein floor)."),
           ("target", 3, "At least 25 g protein at each main meal."),
           ("do", 2, "Lead the plate with the protein anchor, then the plants."),
           ("do", 2, "Protein snacks over sweet ones: skyr, eggs, cottage cheese, edamame."),
           ("measure", 1, "Compare protein against protein_floor_g every day it is logged."),
           ("avoid", 1, "No protein supplements unless recorded clinician advice says so.")],
          {"protein_g_per_kg": 1.6}, [("ISSN position stand: protein and exercise", "https://jissn.biomedcentral.com/articles/10.1186/s12970-017-0177-8")]),
    _pack("plant-forward", "Plant-forward", "diet",
          "Mostly plants, with meat as a side rather than the centre.",
          [("target", 3, "At least 30 different plants a week (herbs, nuts and seeds count)."),
           ("do", 3, "Legumes every day: beans, lentils, chickpeas, peas."),
           ("do", 2, "Meat as a side: small portions, plants fill most of the plate."),
           ("do", 2, "Whole grains and nuts or seeds daily."),
           ("measure", 1, "Count distinct plants across the week's logged meals."),
           ("avoid", 1, "Watch B12, iron and protein when meat drops; food first.")],
          {}, [("EAT-Lancet Commission: Food in the Anthropocene", "https://eatforum.org/eat-lancet-commission/")]),
    _pack("low-fodmap", "Low-FODMAP (gut)", "gut",
          "A short elimination then reintroduction to find personal gut triggers.",
          [("do", 3, "Work with a clinician or dietitian; this is a short-term diagnostic diet."),
           ("do", 3, "Elimination phase 2-6 weeks, then reintroduce one FODMAP group at a time."),
           ("avoid", 2, "Flag common high-FODMAP foods: onion, garlic, wheat, beans, apples, "
                        "pears, honey, milk, sugar alcohols."),
           ("measure", 2, "Log symptoms beside meals during reintroduction."),
           ("do", 1, "Keep the long-term diet as broad as tolerance allows.")],
          {}, [("Monash University FODMAP diet", "https://www.monashfodmap.com/about-fodmap-and-ibs/")]),
    _pack("carb-quality", "Carb quality / glucose friendly", "metabolic",
          "Whole, fibre-rich carbs paired with protein and fat for steadier glucose.",
          [("target", 3, "Fibre at least 30 g a day."),
           ("do", 3, "Whole over refined: whole grains, legumes, intact fruit over juice."),
           ("do", 2, "Pair carbs with protein or fat; vegetables first in the meal."),
           ("target", 2, "Added sugar at most 10 % of kcal."),
           ("avoid", 2, "Sugary drinks and refined-carb-heavy meals with little protein or fibre."),
           ("do", 1, "A short walk after the largest meal.")],
          {"fiber_g_min": 30, "added_sugar_pct_max": 10},
          [("WHO guideline: sugars intake", "https://www.who.int/publications/i/item/9789241549028")]),
    _pack(TIME_RESTRICTED, "Time-restricted eating", "metabolic",
          "A daily eating window with no late snacks; never for diabetes or eating-disorder history.",
          [("target", 3, "Eat within a daily window (eating_window_h, default 10 hours)."),
           ("avoid", 2, "No snacks in the last 2-3 hours before bed."),
           ("do", 2, "Keep total intake and protein on target inside the window."),
           ("do", 1, "Water, black coffee and tea are fine outside the window."),
           ("avoid", 3, "Stop and refer out if it triggers bingeing, dizziness or food anxiety."),
           ("measure", 1, "Read the window from the first and last logged meal times.")],
          {"eating_window_h": 10},
          [("Harvard Health: intermittent fasting", "https://www.health.harvard.edu/blog/intermittent-fasting-surprising-update-2018062914156")]),
    _pack("strength", "Strength & muscle", "training",
          "Regular, progressive strength work with enough protein to build on.",
          [("target", 3, "2-4 strength sessions a week covering all major muscle groups."),
           ("target", 2, "Progressive overload: raise load or volume by at most 10 % a week."),
           ("do", 2, "Protein (20-40 g) in the meal after training."),
           ("do", 2, "At least one rest day between hard sessions for the same muscles."),
           ("measure", 1, "Track sessions and RPE; flag a stalled or falling load."),
           ("avoid", 1, "Keep a deficit moderate while building strength.")],
          {}, [("WHO physical activity guidelines", "https://www.who.int/publications/i/item/9789240015128")]),
    _pack("endurance", "Endurance base", "training",
          "Mostly easy aerobic work with a little hard work and one long session.",
          [("target", 3, "80/20: about 80 % of training time easy, 20 % hard."),
           ("do", 2, "One longer easy session each week."),
           ("do", 2, "Easy means conversational pace or heart-rate zone 2."),
           ("target", 1, "Raise weekly volume by at most 10 %."),
           ("do", 1, "Fuel long sessions; no fasted long efforts in a deficit."),
           ("measure", 1, "Watch training load and resting heart rate for overreach.")],
          {}, [("Seiler: intensity distribution in endurance training", "https://pubmed.ncbi.nlm.nih.gov/20861519/")]),
    _pack("sleep-recovery", "Sleep & recovery", "sleep",
          "Consistent sleep and easier days when recovery is low.",
          [("do", 3, "A consistent bedtime and wake time, weekends included."),
           ("target", 2, "Caffeine cut-off about 8 hours before bed."),
           ("do", 2, "After a poor night or low HRV, make the day's training easy."),
           ("do", 1, "Dim screens and lights in the last hour before bed."),
           ("avoid", 1, "Alcohol near bedtime fragments sleep."),
           ("measure", 1, "Read sleep and HRV as multi-day patterns, never one night.")],
          {}, [("NHS: insomnia and sleep hygiene", "https://www.nhs.uk/conditions/insomnia/")]),
    # HG-13: PRIORITIZE and AVOID lists from the n8n shopping-agent's Hashimoto's health
    # context (reference/n8n-live/extra_shopping_agent.txt).
    _pack("anti-inflammatory", "Anti-inflammatory", "diet",
          "Food-first anti-inflammatory pattern ported from the shopping-agent's Hashimoto's "
          "rules; supports, not treats, autoimmune thyroid conditions and is no substitute for "
          "clinician care.",
          [("do", 3, "Prioritise fish: salmon, mackerel, cod, herring (laks, makrel, torsk, "
                     "sild); choose oily fish most often."),
           ("do", 2, "Include poultry (chicken, turkey; kylling, kalkun) and eggs."),
           ("do", 3, "Eat leafy greens (spinach, cabbage; spinat, kål) and berries; include "
                     "colourful vegetables."),
           ("do", 2, "Use olive oil as the main added fat."),
           ("do", 1, "Season with ginger and turmeric."),
           ("avoid", 3, "Avoid gluten: bread, pasta and cake (brød, pasta, kage)."),
           ("avoid", 2, "Avoid dairy: milk, cheese and cream (mælk, ost, fløde)."),
           ("avoid", 2, "Avoid soy and soy-based foods."),
           ("avoid", 3, "Avoid processed and ultra-processed foods."),
           ("avoid", 3, "Avoid refined sugar and sugary foods and drinks.")],
          {}, [("NIDDK: Hashimoto's disease",
                "https://www.niddk.nih.gov/health-information/endocrine-diseases/hashimotos-disease"),
               ("American Thyroid Association: Hashimoto's thyroiditis",
                "https://www.thyroid.org/hashimotos-thyroiditis/"),
               ("Harvard T.H. Chan School of Public Health: Anti-inflammatory diet",
                "https://www.hsph.harvard.edu/nutritionsource/anti-inflammatory-diet/")]),
    _pack("heart-health", "Heart health", "heart",
          "Fibre, omega-3 fish, less saturated fat and home blood-pressure awareness.",
          [("target", 3, "Saturated fat below 10 % of kcal."),
           ("do", 2, "Omega-3 fish twice a week."),
           ("target", 2, "Fibre at least 30 g a day: oats, legumes, vegetables."),
           ("measure", 2, "Home BP bands on multi-day averages only: < 135/85 normal, 135-159/"
                          "85-99 raised, >= 160/100 high; never say hypertension."),
           ("do", 1, "Regular aerobic activity most days."),
           ("avoid", 1, "Limit salt and alcohol.")],
          {"sat_fat_pct_max": 10, "fiber_g_min": 30},
          [("ESC prevention guidelines 2021", "https://www.escardio.org/Guidelines/Clinical-Practice-Guidelines/2021-ESC-Guidelines-on-cardiovascular-disease-prevention-in-clinical-practice")]),
)
BUILTIN_IDS = tuple(p.id for p in BUILTINS)


# --- Eating-disorder safety (07 §7.1) ----------------------------------------------------------


def _mentions(fact: HealthFact, keywords: Iterable[str]) -> bool:
    haystack = f"{fact.title}\n{fact.detail}".casefold()
    return any(word in haystack for word in keywords)


def has_eating_disorder(facts: Iterable[HealthFact]) -> bool:
    """A live ``condition`` or ``note`` fact names an eating disorder (Danish or English)."""
    return any(f.deleted_at is None and f.kind in ("condition", "note")
               and _mentions(f, EATING_DISORDER_KEYWORDS) for f in facts)


def excluded_principles(facts: Iterable[HealthFact]) -> frozenset[str]:
    """Built-ins that may not be active for this person: ``time-restricted`` on an
    eating-disorder fact (07 §7.1) or a diabetes condition (04 §4.4)."""
    facts = list(facts)
    diabetes = any(f.deleted_at is None and f.kind == "condition"
                   and _mentions(f, DIABETES_KEYWORDS) for f in facts)
    return frozenset({TIME_RESTRICTED}) if diabetes or has_eating_disorder(facts) else frozenset()


def check_active_set(principle_ids: Iterable[str], facts: Iterable[HealthFact]) -> None:
    """Refuse an active set that holds an excluded pack (raises :class:`PrincipleRefused`)."""
    if set(principle_ids) & excluded_principles(facts):
        raise PrincipleRefused(
            "Time-restricted eating cannot be activated with a recorded eating-disorder or "
            "diabetes condition")


async def set_active_principles(
    engine: AsyncEngine, person_key: str, items: list[ActivePrincipleInput],
) -> list[PersonPrinciple]:
    """The safety-checked way to replace a person's active set: the store write after
    :func:`check_active_set` against the person's own confirmed facts (unconfirmed Hale
    proposals never block or enter the active set; 03 §3.2). Callers (HB-23's
    PUT /principles/active, tools) use this, not ``store.set_active_principles`` directly."""
    from . import store  # store imports this module for seeding

    check_active_set((i.principle_id for i in items),
                     await store.list_facts(engine, person_key, confirmed_only=True))
    return await store.set_active_principles(engine, person_key, items)


# --- Seeding ------------------------------------------------------------------------------------


async def seed_builtins(connection: AsyncConnection) -> int:
    """Upsert the built-in library; returns the number of rows written.

    A built-in row is rewritten only when its ``seeded_rev`` is NULL (HB-03's stub) or older
    than :data:`SEED_REV`; custom rows are never touched. The SQL lives in
    :func:`biflok.health.store.seed_builtin_principles`.
    """
    from . import store  # store imports this module for the library

    return await store.seed_builtin_principles(connection, BUILTINS, SEED_REV)


# --- Rendering (04 §4.4) ------------------------------------------------------------------------


def _number(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else f"{value:g}"


def _scoring_line(scoring: Mapping[str, Any]) -> str:
    parts = [f"+{c.get('points')} {c.get('text')}" for c in scoring.get("criteria", [])
             if isinstance(c, Mapping)]
    return f"Meal score ({scoring.get('field', 'score')} 0-10): " + " ".join(parts)


def _block(index: int, pack: HealthPrinciple, active: PersonPrinciple,
           rules: Sequence[PrincipleRule], dropped: int) -> str:
    how = ("firm - state these as requirements" if active.strictness == "firm"
           else "guide - preferences, not requirements")
    lines = [f"{index}. {pack.title} ({how})"]
    if pack.summary:
        lines.append(pack.summary)
    if active.note:
        lines.append("Personal note: " + " ".join(active.note.split()))
    if pack.targets:
        lines.append("Targets: " + ", ".join(
            f"{key} {_number(value)}" for key, value in sorted(pack.targets.items())))
    lines.extend(f"- {_KIND_LABEL[r.kind]}: {r.text}" for r in rules)
    if dropped:
        lines.append(f"({dropped} lower-weight rules left out for length)")
    if pack.scoring:
        lines.append(_scoring_line(pack.scoring))
    return "\n".join(lines)


_OMIT = "… (omitted for length)"


def _fit_lines(text: str, budget: int) -> str:
    if len(text) <= budget: return text
    kept: list[str] = []
    for line in text.splitlines():
        if len("\n".join([*kept, line])) + len(_OMIT) + 2 > budget: break
        kept.append(line)
    return "\n".join([*kept, _OMIT]) if kept else (_OMIT if len(_OMIT) <= budget else "")


def render(active: Sequence[tuple[PersonPrinciple, HealthPrinciple]],
           facts: Sequence[HealthFact] = (), *, budget: int = RENDER_BUDGET, subject_key: str | None = None) -> str:
    """The prompt's principles block: deterministic, at most :data:`RENDER_BUDGET` chars.

    ``active`` pairs each person-principle row with its library row; order is ``position``
    then id, at most six. Excluded packs (eating-disorder or diabetes facts) are left out and
    the kcal floor is stated firmly when an eating disorder is recorded. Over budget, rules
    drop one at a time: ``guide`` packs first, the lowest-precedence pack first, the lowest
    weight then the last rule first; only then ``firm`` packs in the same order.
    """
    excluded = excluded_principles(facts)
    if subject_key is not None: active = [pair for pair in active if pair[0].person_key == subject_key]
    packs = sorted(((a, p) for a, p in active if p.id not in excluded and p.deleted_at is None),
                   key=lambda pair: (pair[0].position, pair[1].id))[:MAX_ACTIVE_PRINCIPLES]
    head = ["## Principles", PRECEDENCE]
    if has_eating_disorder(facts):
        head.append(KCAL_FLOOR_FIRM)
    kept = [list(p.rules) for _, p in packs]
    dropped = [0] * len(packs)
    shown = list(range(len(packs)))

    def assemble() -> str:
        blocks = [_block(n, packs[i][1], packs[i][0], kept[i], dropped[i]) for n, i in enumerate(shown, 1)]
        left = len(packs) - len(shown)
        extra = [f"({left} principles left out for length)"] if left else []
        return "\n\n".join(["\n".join(head), *blocks, *extra]) if packs else "\n".join(head)

    order = sorted(range(len(packs)), key=lambda i: (packs[i][0].strictness == "firm", -i))
    out = assemble()
    for index in order:
        while len(out) > budget and kept[index]:
            rules = kept[index]
            del rules[min(range(len(rules)), key=lambda j: (rules[j].weight, -j))]
            dropped[index] += 1; out = assemble()
    for index in order:
        if len(out) <= budget: break
        if index in shown: shown.remove(index); out = assemble()
    return _fit_lines(out, budget)
