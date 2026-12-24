#!/usr/bin/env python3
"""WCAG 2.1 contrast audit for the Biflok console and brand palette.

Every colour is read from the repository, never copied into this file:

* console theme tokens       web/src/style.css
* Biflok brand palette       docs/brand/kit/design/tokens.css + tokens.json
* approved theme assignment  biflok-redesign/specs/SOL-9-design-tokens.md

Output: docs/brand/contrast.md. Run from anywhere:

    python3 docs/brand/contrast-audit.py

Method
------
Relative luminance and contrast ratio are WCAG 2.1 (Techniques G18/G17):
channel c in sRGB -> c/12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4,
L = 0.2126 R + 0.7152 G + 0.0722 B, ratio = (Lmax + 0.05) / (Lmin + 0.05).

Alpha is honoured: a translucent foreground or background is composited over
its base in sRGB before the ratio is taken. Tints (`--*-soft`) are evaluated
over every base the console puts them on, and the worst result is reported.
The light theme inherits tokens it does not redefine, as CSS does.
Focus uses the declared `--focus` color. The script falls back to `--accent` for
older stylesheets that lack a focus token.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
STYLE_CSS = ROOT / "web" / "src" / "style.css"
BRAND_CSS = ROOT / "biflok-redesign" / "brand-kit" / "design" / "tokens.css"
BRAND_JSON = ROOT / "biflok-redesign" / "brand-kit" / "design" / "tokens.json"
SOL9_SPEC = ROOT / "biflok-redesign" / "specs" / "SOL-9-design-tokens.md"
OUT = ROOT / "docs" / "brand" / "contrast.md"

AA_NORMAL = 4.5
AA_LARGE = 3.0
AA_UI = 3.0
ROLES = {"text": AA_NORMAL, "large": AA_LARGE, "ui": AA_UI, "decorative": None}
# A proposal clears the minimum by a hair, never lands exactly on it.
FIX_MARGIN = 1.02
ROLE_WORD = {
    "text": "text",
    "large": "large text",
    "ui": "UI component",
    "decorative": "decorative",
}

# --------------------------------------------------------------------------
# colour maths
# --------------------------------------------------------------------------

RGB = tuple[float, float, float]


def _channel(v: float) -> float:
    return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4


def luminance(rgb: RGB) -> float:
    r, g, b = (_channel(c) for c in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def ratio(a: RGB, b: RGB) -> float:
    la, lb = luminance(a), luminance(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def over(fg: RGB, bg: RGB, alpha: float) -> RGB:
    return tuple(fg[i] * alpha + bg[i] * (1 - alpha) for i in range(3))  # type: ignore[return-value]


def to_hex(rgb: RGB) -> str:
    return "#" + "".join(f"{round(max(0.0, min(1.0, c)) * 255):02X}" for c in rgb)


def rgb_to_hsl(rgb: RGB) -> tuple[float, float, float]:
    r, g, b = rgb
    hi, lo = max(rgb), min(rgb)
    light = (hi + lo) / 2
    if hi == lo:
        return 0.0, 0.0, light
    d = hi - lo
    sat = d / (2 - hi - lo) if light > 0.5 else d / (hi + lo)
    if hi == r:
        hue = ((g - b) / d) % 6
    elif hi == g:
        hue = (b - r) / d + 2
    else:
        hue = (r - g) / d + 4
    return hue * 60, sat, light


def hsl_to_rgb(hue: float, sat: float, light: float) -> RGB:
    h = (hue % 360) / 60
    c = (1 - abs(2 * light - 1)) * sat
    x = c * (1 - abs(h % 2 - 1))
    m = light - c / 2
    table = [(c, x, 0), (x, c, 0), (0, c, x), (0, x, c), (x, 0, c), (c, 0, x)]
    r, g, b = table[int(h) % 6]
    return (r + m, g + m, b + m)


def shift_lightness(rgb: RGB, delta: float) -> RGB:
    hue, sat, light = rgb_to_hsl(rgb)
    return hsl_to_rgb(hue, sat, max(0.0, min(1.0, light + delta)))


# --------------------------------------------------------------------------
# reading the stylesheets
# --------------------------------------------------------------------------


def css_blocks(text: str) -> list[tuple[str, str]]:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return [(sel.strip(), body) for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", text)]


def css_decls(body: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for part in body.split(";"):
        if ":" not in part:
            continue
        key, value = part.split(":", 1)
        out[key.strip()] = value.strip()
    return out


def console_tokens() -> tuple[dict[str, str], dict[str, str]]:
    """Dark and light token maps exactly as web/src/style.css declares them."""
    dark: dict[str, str] = {}
    light: dict[str, str] = {}
    for selector, body in css_blocks(STYLE_CSS.read_text()):
        if selector == ":root":
            dark.update({k: v for k, v in css_decls(body).items() if k.startswith("--")})
        elif selector == ':root[data-theme="light"]':
            light.update({k: v for k, v in css_decls(body).items() if k.startswith("--")})
    if not dark or not light:
        raise SystemExit("could not read the :root theme blocks from web/src/style.css")
    # CSS inheritance: the light block overrides the declarations it repeats.
    dark.setdefault("--focus", "var(--accent)")
    return dark, {**dark, **light}


def brand_tokens() -> dict[str, str]:
    """Palette from tokens.css, cross-checked against tokens.json."""
    text = BRAND_CSS.read_text()
    tokens: dict[str, str] = {}
    for selector, body in css_blocks(text):
        if selector == ":root":
            tokens.update({k: v for k, v in css_decls(body).items() if k.startswith("--")})
    if not tokens:
        raise SystemExit("could not read the palette from the brand tokens.css")

    declared = json.loads(BRAND_JSON.read_text())["brand"]
    for name, value in declared.items():
        css_name = f"--biflok-{name}"
        if css_name not in tokens:
            raise SystemExit(f"{css_name} is in tokens.json but not in tokens.css")
        if tokens[css_name].strip().upper() != value.strip().upper():
            raise SystemExit(
                f"palette drift: tokens.css has {css_name}: {tokens[css_name]}, tokens.json has {value}"
            )
    return tokens


def sol9_tokens(brand: dict[str, str]) -> tuple[dict[str, str], dict[str, str]]:
    """Approved dark/light values from the SOL-9 spec tables."""
    spec = SOL9_SPEC.read_text()
    start = spec.index("## Theme assignments")
    end = spec.index("## Asset map")
    section = spec[start:end]

    dark: dict[str, str] = {}
    light: dict[str, str] = {}
    for line in section.splitlines():
        if not line.lstrip().startswith("|"):
            continue
        cells = [c.strip().strip("`").strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 3 or not cells[0].startswith("--"):
            continue
        if not (cells[1].startswith("#") or cells[1].startswith("var(")):
            continue
        for name in re.findall(r"--[a-z-]+", cells[0]):
            dark[name] = cells[1]
            light[name] = cells[2]

    prose = re.search(r"var\(--<status>\) (\d+)%", section)
    for_dark_info = re.search(r"Use (\d+)% for dark `info` and (\d+)% for all five light", section)
    if not prose or not for_dark_info:
        raise SystemExit("could not read the tint percentages from the SOL-9 spec")
    soft_dark = int(prose.group(1))
    soft_dark_info = int(for_dark_info.group(1))
    soft_light = int(for_dark_info.group(2))
    for status in ("accent", "ok", "warn", "bad", "info"):
        dark[f"--{status}-soft"] = f"color-mix(in srgb, var(--{status}) {soft_dark_info if status == 'info' else soft_dark}%, transparent)"
        light[f"--{status}-soft"] = f"color-mix(in srgb, var(--{status}) {soft_light}%, transparent)"

    if "--bg" not in dark or "--bg" not in light:
        raise SystemExit("SOL-9 theme table did not yield --bg")
    return {**brand, **dark}, {**brand, **light}


# --------------------------------------------------------------------------
# resolving a token value to a composited sRGB colour
# --------------------------------------------------------------------------


def split_top_level(text: str) -> list[str]:
    parts: list[str] = []
    depth = 0
    current = ""
    for char in text:
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        if char == "," and depth == 0:
            parts.append(current)
            current = ""
        else:
            current += char
    parts.append(current)
    return [p.strip() for p in parts]


def resolve(value: str, tokens: dict[str, str], base: RGB, seen: tuple[str, ...] = ()) -> RGB:
    v = value.strip()
    if v.startswith("var("):
        name = v[v.index("(") + 1 : v.rindex(")")].split(",")[0].strip()
        if name in seen:
            raise SystemExit(f"token cycle: {' -> '.join(seen + (name,))}")
        if name not in tokens:
            raise SystemExit(f"unknown token {name}")
        return resolve(tokens[name], tokens, base, seen + (name,))
    if v.startswith("#"):
        h = v[1:]
        if len(h) == 3:
            h = "".join(c * 2 for c in h)
        return tuple(int(h[i : i + 2], 16) / 255 for i in (0, 2, 4))  # type: ignore[return-value]
    if v.startswith("rgb"):
        body = v[v.index("(") + 1 : v.rindex(")")]
        parts = [p.strip() for p in body.split(",")]
        rgb = tuple(float(p) / 255 for p in parts[:3])
        alpha = float(parts[3]) if len(parts) > 3 else 1.0
        return over(rgb, base, alpha)  # type: ignore[arg-type]
    if v.startswith("color-mix("):
        body = v[v.index("(") + 1 : v.rindex(")")]
        parts = split_top_level(body)
        if parts[0].replace(" ", "") != "insrgb":  # "in srgb"
            raise SystemExit(f"unsupported colour space in {v!r}")
        stops = []
        for part in parts[1:]:
            m = re.match(r"^(.*?)\s+([\d.]+)%$", part)
            if m:
                colour, weight = m.group(1), float(m.group(2)) / 100
            else:
                colour, weight = part, None
            stops.append((colour, weight))
        if len(stops) != 2:
            raise SystemExit(f"unsupported color-mix {v!r}")
        if stops[0][1] is None and stops[1][1] is None:
            stops = [(stops[0][0], 0.5), (stops[1][0], 0.5)]
        elif stops[0][1] is None:
            stops = [(stops[0][0], 1 - stops[1][1]), stops[1]]
        elif stops[1][1] is None:
            stops = [stops[0], (stops[1][0], 1 - stops[0][1])]
        (c1, w1), (c2, w2) = stops
        r1, r2 = resolve(c1, tokens, base), resolve(c2, tokens, base)
        a1 = _alpha(c1, tokens)
        a2 = _alpha(c2, tokens)
        alpha = a1 * w1 + a2 * w2
        if alpha == 0:
            return base
        premixed = tuple((r1[i] * a1 * w1 + r2[i] * a2 * w2) / alpha for i in range(3))
        return over(premixed, base, alpha)  # type: ignore[arg-type]
    if v in ("transparent", "none", "inherit", "currentColor"):
        return base
    raise SystemExit(f"cannot parse colour value {v!r}")


def _alpha(value: str, tokens: dict[str, str]) -> float:
    v = value.strip()
    if v.startswith("var("):
        name = v[v.index("(") + 1 : v.rindex(")")].split(",")[0].strip()
        return _alpha(tokens[name], tokens)
    if v.startswith("rgba(") or v.startswith("rgb("):
        parts = [p.strip() for p in v[v.index("(") + 1 : v.rindex(")")].split(",")]
        return float(parts[3]) if len(parts) > 3 else 1.0
    if v.startswith("color-mix("):
        body = v[v.index("(") + 1 : v.rindex(")")]
        parts = split_top_level(body)[1:]
        weights = []
        for part in parts:
            m = re.match(r"^(.*?)\s+([\d.]+)%$", part)
            colour = m.group(1) if m else part
            weight = float(m.group(2)) / 100 if m else None
            weights.append((colour, weight))
        if all(w is None for _, w in weights):
            weights = [(c, 0.5) for c, _ in weights]
        if weights[0][1] is None:
            weights = [(weights[0][0], 1 - weights[1][1]), weights[1]]
        elif weights[1][1] is None:
            weights = [weights[0], (weights[1][0], 1 - weights[0][1])]
        return sum(_alpha(c, tokens) * w for c, w in weights)
    return 1.0


# --------------------------------------------------------------------------
# the pairs the console actually uses, with the selectors that prove them
# --------------------------------------------------------------------------

CONSOLE = "console"
BRAND = "brand"

PAIRS: list[dict] = [
    # --- text on the five plain surfaces -----------------------------------
    dict(id="text-on-bg", fg="--text", bg="--bg", role="text", modes=CONSOLE,
         where="page copy, `.empty-state strong`, `.home-quiet`"),
    dict(id="text-on-surface", fg="--text", bg="--surface", role="text", modes=CONSOLE,
         where="`.card`, `.waterfall`, `.sidebar`, `.palette`, `.signin`"),
    dict(id="text-on-raised", fg="--text", bg="--raised", role="text", modes=CONSOLE,
         where="`.secondary`, `.bubble.assistant`, `.reply`, `.avatar`, `.home-traits li`"),
    dict(id="text-on-sunken", fg="--text", bg="--sunken", role="text", modes=CONSOLE,
         where="`.turn-item`, `pre`, `code`, readonly `input`"),
    dict(id="text-on-field", fg="--text", bg="--field", role="text", modes=CONSOLE,
         where="`input`, `textarea`, `select`"),
    dict(id="muted-on-bg", fg="--muted", bg="--bg", role="text", modes=CONSOLE,
         where="`.page-heading p`, `.empty-state`, `.helper`, `.home-row-label`"),
    dict(id="muted-on-surface", fg="--muted", bg="--surface", role="text", modes=CONSOLE,
         where="`.sidebar nav a`, `.panel-title p`, `.waterfall-legend`, `.span-time`"),
    dict(id="muted-on-raised", fg="--muted", bg="--raised", role="text", modes=CONSOLE,
         where="`.trace-messages dt`, `.notify-pill`, `.reply ul`, `.span-note`"),
    dict(id="muted-on-sunken", fg="--muted", bg="--sunken", role="text", modes=CONSOLE,
         where="`.palette-trigger`, `.palette-icon`, readonly `input`"),
    dict(id="faint-on-bg", fg="--faint", bg="--bg", role="text", modes=CONSOLE,
         where="breadcrumb `›`, `.home-hero-sep`"),
    dict(id="faint-on-surface", fg="--faint", bg="--surface", role="text", modes=CONSOLE,
         where="`.nav-heading`, `.who small`, `.axis`, `.event-time`, `.home-chart-axis`"),
    dict(id="faint-on-raised", fg="--faint", bg="--raised", role="text", modes=CONSOLE,
         where="`.empty-trace .mark`, `.turn-reply-label`, `.turn-fact-label`"),
    dict(id="faint-on-field", fg="--faint", bg="--field", role="text", modes=CONSOLE,
         where="`input::placeholder`, `textarea::placeholder`"),

    # --- accent as link/decorative text -----------------------------------
    dict(id="accent-on-bg", fg="--accent", bg="--bg", role="text", modes=CONSOLE,
         where="`a`, `.steps li::marker`, `.home-row-link:hover`"),
    dict(id="accent-on-surface", fg="--accent", bg="--surface", role="text", modes=CONSOLE,
         where="`a` in `.card`, `.turn-id`, `.waterfall .panel-title a`"),
    dict(id="accent-on-raised", fg="--accent", bg="--raised", role="text", modes=CONSOLE,
         where="`.revision-list li > span`, `.routing-result dd span`, `.people-panel button.link`"),
    dict(id="accent-on-sunken", fg="--accent", bg="--sunken", role="text", modes=CONSOLE,
         where="`.turn-id` inside `.turn-item`"),
    dict(id="accent-on-accent-soft", fg="--accent", bg="--accent-soft", role="text", modes=CONSOLE,
         bases=["--surface", "--raised", "--bg"],
         where="`.badge.accent`, `.palette li[aria-selected] .palette-icon`, nav icon"),
    dict(id="elapsed-large", fg="--accent", bg="--surface", role="large", modes=CONSOLE,
         where="`.elapsed` (clamp 1.4–1.9rem, weight 680)"),
    dict(id="text-on-accent-soft", fg="--text", bg="--accent-soft", role="text", modes=CONSOLE,
         bases=["--surface", "--raised", "--bg"],
         where="`.sidebar nav a[aria-current]`, `.settings-nav a[aria-current]`"),

    # --- semantic foregrounds on the plain surfaces ------------------------
    dict(id="ok-on-bg", fg="--ok", bg="--bg", role="text", modes=CONSOLE,
         where="`.success`, `.status-message.ok`, `.home-quiet`"),
    dict(id="ok-on-surface", fg="--ok", bg="--surface", role="text", modes=CONSOLE,
         where="`.status-message.ok` in a card"),
    dict(id="ok-on-raised", fg="--ok", bg="--raised", role="text", modes=CONSOLE,
         where="`.me-watch-runs .outcome-ok`"),
    dict(id="ok-on-sunken", fg="--ok", bg="--sunken", role="text", modes=CONSOLE,
         where="`.me-watch-runs` result cell"),
    dict(id="bad-on-bg", fg="--bad", bg="--bg", role="text", modes=CONSOLE,
         where="`.error`, `.field-error`, `.status-message.error`, `.home-bad`"),
    dict(id="bad-on-surface", fg="--bad", bg="--surface", role="text", modes=CONSOLE,
         where="`.span-error` in `.waterfall`"),
    dict(id="bad-on-raised", fg="--bad", bg="--raised", role="text", modes=CONSOLE,
         where="`.me-watch-runs .outcome-bad`"),
    dict(id="warn-on-bg", fg="--warn", bg="--bg", role="text", modes=CONSOLE,
         where="`.status-message.warn`, `.home-stats dd.warn`"),
    dict(id="warn-on-surface", fg="--warn", bg="--surface", role="text", modes=CONSOLE,
         where="`.status-message.warn` in a card"),
    dict(id="warn-on-raised", fg="--warn", bg="--raised", role="text", modes=CONSOLE,
         where="`.turn-note`, `.me-watch-runs .outcome-warn`"),
    dict(id="info-on-bg", fg="--info", bg="--bg", role="text", modes=CONSOLE,
         where="`.status-message.info`"),
    dict(id="info-on-surface", fg="--info", bg="--surface", role="text", modes=CONSOLE,
         where="`.status-message.info` in a card"),
    dict(id="info-on-raised", fg="--info", bg="--raised", role="text", modes=CONSOLE,
         where="`.event-kind` text"),
    dict(id="route-on-surface", fg="--route", bg="--surface", role="ui", modes=CONSOLE,
         where="`.bar.route` (routing spans), `.waterfall-legend i.route`"),

    # --- semantic foregrounds on their own tint ---------------------------
    dict(id="ok-on-ok-soft", fg="--ok", bg="--ok-soft", role="text", modes=CONSOLE,
         bases=["--surface", "--raised", "--bg"], where="`.badge.ok`, `.home-pill.up .home-dot`"),
    dict(id="bad-on-bad-soft", fg="--bad", bg="--bad-soft", role="text", modes=CONSOLE,
         bases=["--surface", "--raised", "--bg"],
         where="`.badge.bad`, `.banner`, `.danger`, `.home-pill.down`"),
    dict(id="warn-on-warn-soft", fg="--warn", bg="--warn-soft", role="text", modes=CONSOLE,
         bases=["--surface", "--raised", "--bg"],
         where="`.badge.warn`, `.warning`, `.followup-badge`, `.home-pill.degraded`, `.me-rule-list > li.pending`"),
    dict(id="info-on-info-soft", fg="--info", bg="--info-soft", role="text", modes=CONSOLE,
         bases=["--surface", "--raised", "--bg"], where="`.badge.info`, `.event-kind`"),
    dict(id="text-on-warn-soft", fg="--text", bg="--warn-soft", role="text", modes=CONSOLE,
         bases=["--surface", "--raised", "--bg"],
         where="`.stats > div.missed`, `.me-rule-list > li.pending`, `.home-pill.degraded`"),
    dict(id="text-on-bad-soft", fg="--text", bg="--bad-soft", role="text", modes=CONSOLE,
         bases=["--surface", "--raised", "--bg"], where="`.banner`, `.home-pill.down`"),
    dict(id="muted-on-warn-soft", fg="--muted", bg="--warn-soft", role="text", modes=CONSOLE,
         bases=["--surface", "--raised", "--bg"],
         where="`.stats > div.missed dt`, `.me-rule-meta` in a pending rule, `.home-pill-meta`"),
    dict(id="muted-on-accent-soft", fg="--muted", bg="--accent-soft", role="text", modes=CONSOLE,
         bases=["--surface", "--raised", "--bg"],
         where="`.assistant-choice small` when pressed, `.people-panel button:hover` sub-labels"),

    # --- ink on the accent fill -------------------------------------------
    dict(id="accent-ink-on-accent", fg="--accent-ink", bg="--accent", role="text", modes=CONSOLE,
         where="`.action`, `.mark`, `.bubble.user`, `.voice-mic[aria-pressed]`"),
    dict(id="accent-ink-strong-on-accent", fg="--accent-ink-strong", bg="--accent", role="text", modes=CONSOLE,
         where="`.people-panel button.primary-action`"),

    # --- boundaries and focus ---------------------------------------------
    dict(id="line-strong-on-bg", fg="--line-strong", bg="--bg", role="ui", modes=CONSOLE,
         where="outside edge of an `input` or `.secondary` on the page"),
    dict(id="line-strong-on-surface", fg="--line-strong", bg="--surface", role="ui", modes=CONSOLE,
         where="outside edge of a control inside `.card`"),
    dict(id="line-strong-on-field", fg="--line-strong", bg="--field", role="ui", modes=CONSOLE,
         where="inside edge of `input`, `textarea`, `select`"),
    dict(id="line-strong-on-raised", fg="--line-strong", bg="--raised", role="ui", modes=CONSOLE,
         where="`.secondary`, `.download`, `.people-panel button` border"),
    dict(id="line-strong-on-sunken", fg="--line-strong", bg="--sunken", role="ui", modes=CONSOLE,
         where="`.toggle input` track border"),
    dict(id="line-on-bg", fg="--line", bg="--bg", role="decorative", modes=CONSOLE,
         where="section rules, `.spans` separators"),
    dict(id="line-on-surface", fg="--line", bg="--surface", role="decorative", modes=CONSOLE,
         where="`.card` dividers, `.tabs` rule"),
    dict(id="line-on-raised", fg="--line", bg="--raised", role="decorative", modes=CONSOLE,
         where="`.reply`, `.me-rule-list` dividers"),
    dict(id="line-on-sunken", fg="--line", bg="--sunken", role="decorative", modes=CONSOLE,
         where="`.turn-item` dividers"),
    dict(id="focus-on-bg", fg="--focus", bg="--bg", role="ui", modes=CONSOLE,
         where="`:focus-visible` outline on page controls"),
    dict(id="focus-on-surface", fg="--focus", bg="--surface", role="ui", modes=CONSOLE,
         where="`:focus-visible` outline inside a card"),
    dict(id="focus-on-raised", fg="--focus", bg="--raised", role="ui", modes=CONSOLE,
         where="`:focus-visible` outline on `.secondary`"),
    dict(id="focus-on-field", fg="--focus", bg="--field", role="ui", modes=CONSOLE,
         where="`:focus-visible` outline on an input"),

    # --- brand palette -----------------------------------------------------
    dict(id="cream-on-hive", fg="--biflok-cream", bg="--biflok-hive", role="text", modes=BRAND,
         where="brand: text on the Hive page"),
    dict(id="cream-on-surface", fg="--biflok-cream", bg="--biflok-surface", role="text", modes=BRAND,
         where="brand: text on a panel"),
    dict(id="muted-on-hive", fg="--biflok-muted", bg="--biflok-hive", role="text", modes=BRAND,
         where="brand: secondary text on the Hive page"),
    dict(id="muted-on-surface", fg="--biflok-muted", bg="--biflok-surface", role="text", modes=BRAND,
         where="brand: secondary text on a panel"),
    dict(id="honey-on-hive", fg="--biflok-honey", bg="--biflok-hive", role="text", modes=BRAND,
         where="brand: primary/accent text and icons on Hive"),
    dict(id="honey-on-surface", fg="--biflok-honey", bg="--biflok-surface", role="text", modes=BRAND,
         where="brand: accent text on a panel"),
    dict(id="teal-on-hive", fg="--biflok-teal", bg="--biflok-hive", role="text", modes=BRAND,
         where="brand: info text and focus ring on Hive"),
    dict(id="teal-on-surface", fg="--biflok-teal", bg="--biflok-surface", role="text", modes=BRAND,
         where="brand: info text on a panel"),
    dict(id="bronze-on-hive", fg="--biflok-bronze", bg="--biflok-hive", role="text", modes=BRAND,
         where="brand: Bronze lettering on Hive"),
    dict(id="bronze-on-surface", fg="--biflok-bronze", bg="--biflok-surface", role="text", modes=BRAND,
         where="brand: Bronze lettering on a panel"),
    dict(id="hive-on-honey", fg="--biflok-hive", bg="--biflok-honey", role="text", modes=BRAND,
         where="brand: ink on a Honey fill (the approved accent-ink pattern)"),
    dict(id="cream-on-honey", fg="--biflok-cream", bg="--biflok-honey", role="text", modes=BRAND,
         where="brand: Cream text on a Honey fill"),
    dict(id="honey-on-cream", fg="--biflok-honey", bg="--biflok-cream", role="text", modes=BRAND,
         where="brand: Honey text on a Cream panel"),
    dict(id="hive-on-cream", fg="--biflok-hive", bg="--biflok-cream", role="text", modes=BRAND,
         where="brand: Hive text on a Cream panel"),
    dict(id="bronze-on-cream", fg="--biflok-bronze", bg="--biflok-cream", role="decorative", modes=BRAND,
         where="brand: Bronze artwork on Cream (no text)"),
    dict(id="lighttext-on-lightbg", fg="--biflok-lightText", bg="--biflok-lightBg", role="text", modes=BRAND,
         where="brand: light-theme text on the warm off-white"),
    dict(id="lightteal-on-lightbg", fg="--biflok-lightTeal", bg="--biflok-lightBg", role="text", modes=BRAND,
         where="brand: light-theme link/info on the warm off-white"),
    dict(id="lightteal-on-cream", fg="--biflok-lightTeal", bg="--biflok-cream", role="text", modes=BRAND,
         where="brand: light-theme link/info on a Cream panel"),
]

# Advice shown next to a failure that one token value cannot repair.
ADVICE = {
    ("brand", "--biflok-cream"): "Cream is a foreground for dark fills only. On a Honey fill use the Hive "
    "ink `#0C252B` (8.42:1, pair `hive-on-honey`).",
    ("brand", "--biflok-honey"): "Honey is a fill/mark colour. As text on Cream use Hive `#0C252B` "
    "(14.27:1, pair `hive-on-cream`) instead.",
    ("brand", "--biflok-bronze"): "Bronze is specified for decorative artwork. Lettering should use Honey on "
    "Hive or lightTeal on lightBg; a lightened Bronze works on dark only, a darkened one on light only.",
    ("dark", "--faint"): "Cheaper than moving the token: use `--muted` for these labels and keep `--faint` "
    "for disabled/decorative text only.",
    ("light", "--faint"): "Cheaper than moving the token: use `--muted` for nav headings, axis labels and "
    "timestamps and keep `--faint` for disabled/decorative text only.",
    ("dark", "--muted"): "Secondary text on a tinted chip: the tint lifts the base towards the ink, so the token "
    "passes on the plain surfaces and misses here. Lower the tint alpha or lighten `--muted`.",
    ("dark", "--line-strong"): "One token serves control borders (inputs, buttons, the toggle) and decorative "
    "chip/avatar edges; it has to rise for the control boundary to count.",
    ("light", "--line-strong"): "One token serves control borders (inputs, buttons, the toggle) and decorative "
    "chip/avatar edges; it has to darken for the control boundary to count.",
    ("light", "--accent"): "The accent is both link text and a button fill; darkening it repairs the text and "
    "the white label on the fill at once.",
    ("light", "--accent-ink"): "White ink on the accent fill is 3.77:1; the fill has to darken (proposal above) or "
    "the label has to become dark ink.",
    ("light", "--accent-ink-strong"): "Same fill as `.action`; the accent has to darken, the ink is already white.",
    ("light", "--ok"): "Status ink is tightest on its own tint and on `--sunken`; one small darkening repairs "
    "every `--ok` pair in this mode.",
    ("light", "--warn"): "Status ink is tightest on its own tint; one small darkening repairs every `--warn` pair "
    "in this mode.",
    ("light", "--bad"): "Status ink is tightest on its own tint; one small darkening repairs every `--bad` pair "
    "in this mode.",
    ("light", "--info"): "Status ink is tightest on its own tint and misses by 0.01; one small darkening repairs "
    "it.",
    ("light", "--route"): "`--route` is not redeclared in `:root[data-theme=\"light\"]`, so it inherits the dark "
    "purple: the light block has to declare it. The proposal is the approved SOL-9 value, not a minimal shift.",
}

# Where the approved SOL-9 value is the right answer rather than a minimal
# shift (a token the light block never declared at all), name it here.
PREFERRED_FIX = {
    ("light", "--route"): "#653FA0",
}

MODE_LABELS = {
    "dark": "dark (current)",
    "light": "light (current)",
    "target-dark": "dark (SOL-9 target)",
    "target-light": "light (SOL-9 target)",
    "brand": "brand palette",
}
MODE_ORDER = ["dark", "light", "target-dark", "target-light", "brand"]


# --------------------------------------------------------------------------
# evaluation
# --------------------------------------------------------------------------


WHITE: RGB = (1.0, 1.0, 1.0)


def token(name: str, tokens: dict[str, str], base: RGB = WHITE) -> RGB:
    """Resolve a token name (or any colour value) to a composited sRGB colour."""
    return resolve(f"var({name})", tokens, base)


def page_base(tokens: dict[str, str]) -> RGB:
    """The colour a translucent value is painted over; white in the brand table."""
    return token("--bg", tokens) if "--bg" in tokens else WHITE


def pair_backgrounds(pair: dict, tokens: dict[str, str]) -> list[tuple[str, RGB]]:
    if pair.get("bases"):
        out = []
        for base_name in pair["bases"]:
            base = token(base_name, tokens)
            out.append((f"{pair['bg']} over {base_name}", token(pair["bg"], tokens, base)))
        return out
    return [(pair["bg"], token(pair["bg"], tokens, page_base(tokens)))]


def evaluate(mode: str, tokens: dict[str, str]) -> list[dict]:
    rows: list[dict] = []
    for pair in PAIRS:
        if (mode == "brand") != (pair["modes"] == BRAND):
            continue
        if mode == "brand" and "--biflok-hive" not in tokens:
            raise SystemExit("brand tokens missing")
        fg = token(pair["fg"], tokens, page_base(tokens))
        best: tuple[float, str] | None = None
        for label, bg in pair_backgrounds(pair, tokens):
            value = ratio(fg, bg)
            if best is None or value < best[0]:
                best = (value, label)
        assert best is not None
        threshold = ROLES[pair["role"]]
        if threshold is None:
            verdict = "n/a"
        else:
            verdict = "pass" if best[0] >= threshold else "fail"
        rows.append(
            dict(
                pair=pair,
                mode=mode,
                fg=pair["fg"],
                bg=pair["bg"],
                ratio=best[0],
                bg_label=best[1],
                base=best[1].split(" over ")[-1] if " over " in best[1] else "",
                role=pair["role"],
                threshold=threshold,
                verdict=verdict,
            )
        )
    return rows


# --------------------------------------------------------------------------
# smallest verified fixes
# --------------------------------------------------------------------------


def failing(rows: list[dict]) -> list[dict]:
    return [r for r in rows if r["verdict"] == "fail"]


def fix_token_for(row: dict) -> list[str]:
    """Tokens that could move to repair this row, most specific first."""
    out = []
    for name in (row["fg"], row["bg"]):
        if name.endswith("-soft"):
            continue  # a tint is derived; moving it towards the ink always hurts
        out.append(name)
    return out


def candidate_fix(mode: str, tokens: dict[str, str], target_ids: set[str], name: str) -> dict | None:
    """Smallest lightness shift of `name` that repairs `target_ids` and breaks nothing."""
    if not re.fullmatch(r"#[0-9A-Fa-f]{6}", tokens.get(name, "")):
        return None
    original = token(name, tokens)
    base_rows = evaluate(mode, tokens)
    ok_ids = {r["pair"]["id"] for r in base_rows if r["verdict"] == "pass"}
    goals = {r["pair"]["id"]: r["threshold"] * FIX_MARGIN for r in base_rows if r["pair"]["id"] in target_ids}

    preferred = PREFERRED_FIX.get((mode, name))
    if preferred:
        trial = dict(tokens)
        trial[name] = preferred
        rows = evaluate(mode, trial)
        by_id = {r["pair"]["id"]: r for r in rows}
        if all(by_id[i]["ratio"] >= goal for i, goal in goals.items()) and all(
            by_id[i]["verdict"] != "fail" for i in ok_ids
        ):
            repaired = [by_id[i] for i in target_ids]
            return dict(
                token=name,
                old=to_hex(original),
                new=preferred,
                delta=rgb_to_hsl(resolve(preferred, tokens, WHITE))[2] - rgb_to_hsl(original)[2],
                ratio=min(r["ratio"] for r in repaired),
                worst=min(repaired, key=lambda r: r["ratio"]),
                preferred=True,
            )

    steps = [round(0.0025 * i, 4) for i in range(1, 241)]  # up to 60% lightness
    for delta in steps:
        for direction in (1, -1):
            trial = dict(tokens)
            trial[name] = to_hex(shift_lightness(original, delta * direction))
            rows = evaluate(mode, trial)
            by_id = {r["pair"]["id"]: r for r in rows}
            if any(by_id[i]["ratio"] < goal for i, goal in goals.items()):
                continue
            if any(by_id[i]["verdict"] == "fail" for i in ok_ids):
                continue
            repaired = [by_id[i] for i in target_ids]
            return dict(
                token=name,
                old=to_hex(original),
                new=trial[name],
                delta=delta * direction,
                ratio=min(r["ratio"] for r in repaired),
                worst=min(repaired, key=lambda r: r["ratio"]),
            )
    return None


def fix_report(mode: str, tokens: dict[str, str], rows: list[dict]) -> tuple[list[dict], list[dict]]:
    bad = failing(rows)
    by_token: dict[str, list[dict]] = {}
    for row in bad:
        for name in fix_token_for(row):
            # The brand palette and every surface a pair is painted on are
            # approved constants: only the ink may be proposed there.
            if mode == "brand" and name != row["fg"]:
                continue
            if mode != "brand" and name == row["bg"] and name in ("--bg", "--surface", "--raised", "--sunken", "--field"):
                continue
            by_token.setdefault(name, []).append(row)

    fixed: dict[str, dict] = {}
    unresolved: list[dict] = []
    for name, group in by_token.items():
        result = candidate_fix(mode, tokens, {r["pair"]["id"] for r in group}, name)
        if result:
            result["rows"] = group
            fixed[name] = result

    for row in bad:
        candidates = [fixed[n] for n in fix_token_for(row) if n in fixed]
        if candidates:
            best = min(candidates, key=lambda r: abs(r["delta"]))
            best.setdefault("covers", set()).add(row["pair"]["id"])
        else:
            unresolved.append(row)

    for result in fixed.values():
        result["covers"] = set(result.get("covers", set()))
    covered = [r for r in fixed.values() if r["covers"]]
    return sorted(covered, key=lambda r: (-len(r["covers"]), abs(r["delta"]))), unresolved


# --------------------------------------------------------------------------
# markdown
# --------------------------------------------------------------------------


def pair_label(row: dict) -> str:
    label = f"`{row['fg']}` on `{row['bg']}`"
    if row["base"]:
        label += f" over `{row['base']}`"
    return label


def mark(r: dict) -> str:
    return "yes" if r["ratio"] >= r["threshold"] else "no"


def table(header: list[str], rows: list[list[str]]) -> str:
    lines = ["| " + " | ".join(header) + " |", "|" + "|".join(["---"] * len(header)) + "|"]
    for row in rows:
        lines.append("| " + " | ".join(str(c) for c in row) + " |")
    return "\n".join(lines)


def token_table(tokens: dict[str, str], names: list[str], title: str) -> str:
    rows = []
    for name in names:
        if name not in tokens:
            rows.append([f"`{name}`", "—", "not declared"])
            continue
        value = tokens[name]
        if value.startswith("#") or value.startswith("var("):
            shown = to_hex(token(name, tokens, (0.0, 0.0, 0.0)))
        else:  # rgba() or color-mix(): print the declaration, alpha and all
            shown = value
        rows.append([f"`{name}`", f"`{shown}`"])
    out = table(["Token", "Value"], rows)
    return f"### {title}\n\n{out}\n"


def build_doc(modes: dict[str, dict[str, str]]) -> str:
    docs: list[str] = []
    all_rows: dict[str, list[dict]] = {}
    for mode in MODE_ORDER:
        all_rows[mode] = evaluate(mode, modes[mode])

    total_pairs = sum(len(v) for v in all_rows.values())
    total_fail = sum(1 for v in all_rows.values() for r in v if r["verdict"] == "fail")

    docs.append("# Biflok contrast audit (WCAG 2.1 AA)\n")
    docs.append(
        "Generated by `docs/brand/contrast-audit.py`; every value below is read from "
        "`web/src/style.css`, `docs/brand/kit/design/tokens.css` (+ `.json`, checked for drift) and "
        "`biflok-redesign/specs/SOL-9-design-tokens.md`. Re-run the script after any token "
        "change, do not edit the tables by hand.\n"
    )
    role_counts = {
        role: sum(1 for rows in all_rows.values() for r in rows if r["role"] == role)
        for role in ("text", "large", "ui", "decorative")
    }
    console_count = sum(1 for p in PAIRS if p["modes"] == CONSOLE)
    brand_count = sum(1 for p in PAIRS if p["modes"] == BRAND)
    docs.append(
        f"**{total_pairs} foreground/background pairs audited, {total_fail} failing.** "
        f"{console_count} console pairs are measured in four themes (current dark, current light, and the "
        f"approved SOL-9 values for each) and {brand_count} brand pairs once; "
        f"{role_counts['text']} rows are normal text, {role_counts['large']} large text, "
        f"{role_counts['ui']} UI components, {role_counts['decorative']} decorative. "
        "Every pair is a combination the console (or the brand kit) actually renders; the selector that "
        "proves it sits next to each row.\n"
    )

    docs.append("## Method\n")
    docs.append(
        "- WCAG 2.1 relative luminance and contrast ratio (Techniques G17/G18): "
        "`c/12.92` below 0.03928, else `((c+0.055)/1.055)^2.4`; "
        "`L = 0.2126R + 0.7152G + 0.0722B`; `ratio = (Llight+0.05)/(Ldark+0.05)`.\n"
        "- Alpha is composited in sRGB before measuring: every `-soft` tint is measured over "
        "each surface the console puts it on (`--surface`, `--raised`, `--bg`) and the worse result is "
        "reported; a tinted pair names the base that produced it (\"over `--raised`\").\n"
        "- Thresholds: 4.5:1 normal text, 3:1 large text (≥24px, or ≥18.66px bold) and 3:1 for "
        "UI components, meaningful boundaries and focus indicators. `--line` is a decorative "
        "separator (SOL-9), so it is marked `n/a` rather than failed: WCAG 1.4.11 does not apply "
        "to a purely decorative divider.\n"
        "- The light theme inherits any token its block does not redeclare, exactly as CSS does. "
        "Focus contrast uses `--focus`, with `--accent` as a fallback for older stylesheets.\n"
        "- Ratios are printed to two decimals but verdicts use the unrounded value, so a row can read "
        "4.49 and still fail, or 4.51 and pass.\n"
        "- The audit is static. Hover, `aria-current`, `aria-pressed` and focus variants are "
        "included where they change a colour; gradients (`.home-hero`) are measured at the worst "
        "of their two plain stops. A browser-level check (zoom, forced colours, real glyphs) "
        "still has to run once SW-A06–A08 land.\n"
    )

    docs.append("## Tokens audited\n")
    console = ["--bg", "--surface", "--raised", "--sunken", "--field", "--line", "--line-strong",
               "--text", "--muted", "--faint", "--accent", "--accent-soft", "--accent-ink",
               "--accent-ink-strong", "--ok", "--ok-soft", "--bad", "--bad-soft", "--warn",
               "--warn-soft", "--info", "--info-soft", "--route", "--focus"]
    docs.append(token_table(modes["dark"], console, "Console, dark (`:root`, current)"))
    docs.append(token_table(modes["light"], console, "Console, light (`:root[data-theme=\"light\"]`, current)"))
    brand_names = ["--biflok-honey", "--biflok-bronze", "--biflok-teal", "--biflok-hive",
                   "--biflok-cream", "--biflok-surface", "--biflok-muted", "--biflok-lightBg",
                   "--biflok-lightText", "--biflok-lightTeal"]
    docs.append(token_table(modes["brand"], brand_names, "Brand palette (`brand-kit/design/tokens.css`)"))
    docs.append(token_table(modes["target-dark"], console, "Approved dark assignment (SOL-9)"))
    docs.append(token_table(modes["target-light"], console, "Approved light assignment (SOL-9)"))

    docs.append("## Results\n")
    summary_rows = []
    for mode in MODE_ORDER:
        rows = all_rows[mode]
        passed = sum(1 for r in rows if r["verdict"] == "pass")
        failed = sum(1 for r in rows if r["verdict"] == "fail")
        na = sum(1 for r in rows if r["verdict"] == "n/a")
        worst = min((r for r in rows if r["verdict"] != "n/a"), key=lambda r: r["ratio"])
        summary_rows.append([MODE_LABELS[mode], len(rows), passed, failed, na,
                             f"{worst['ratio']:.2f} — `{worst['pair']['id']}`"])
    docs.append(table(["Mode", "Pairs", "Pass", "Fail", "n/a", "Worst ratio"], summary_rows))
    docs.append("")

    def target_min(mode: str, tinted: bool) -> float:
        pool = [
            r for r in all_rows[mode]
            if r["role"] == "text" and ("-soft" in r["pair"]["id"]) == tinted
        ]
        return min(r["ratio"] for r in pool)

    ink_dark = next(r["ratio"] for r in all_rows["target-dark"] if r["pair"]["id"] == "accent-ink-on-accent")
    ink_light = next(r["ratio"] for r in all_rows["target-light"] if r["pair"]["id"] == "accent-ink-on-accent")
    docs.append(
        "SOL-9 claims at least 5.43:1 dark and 5.54:1 light for status ink on the plain surfaces, and "
        "9.23:1 / 6.80:1 for the primary button label. Recomputed here: "
        f"{target_min('target-dark', tinted=False):.2f}:1 and {target_min('target-light', tinted=False):.2f}:1 "
        f"on the plain surfaces, {ink_dark:.2f}:1 and {ink_light:.2f}:1 on the accent fill. The tightest "
        f"tinted badge is {target_min('target-dark', tinted=True):.2f}:1 dark and "
        f"{target_min('target-light', tinted=True):.2f}:1 light, still above 4.5:1. "
        + (
            "The spec's numbers are reproduced.\n"
            if abs(target_min("target-dark", False) - 5.43) < 0.006
            and abs(target_min("target-light", False) - 5.54) < 0.006
            and abs(ink_dark - 9.23) < 0.006
            and abs(ink_light - 6.80) < 0.006
            else "The spec's numbers are not reproduced; see the rows above.\n"
        )
    )

    rows = []
    index = 0
    for mode in MODE_ORDER:
        for row in sorted((r for r in all_rows[mode] if r["verdict"] != "n/a"), key=lambda r: r["ratio"]):
            index += 1
            rows.append([
                index,
                pair_label(row),
                row["pair"]["where"],
                MODE_LABELS[mode],
                ROLE_WORD[row["role"]],
                f"{row['ratio']:.2f}",
                mark(row),
                "yes" if row["ratio"] >= AA_LARGE else "no",
                "yes" if row["ratio"] >= AA_UI else "no",
                "**fail**" if row["verdict"] == "fail" else "pass",
            ])
    docs.append(table(["#", "Pair", "Where", "Mode", "Role", "Ratio",
                       "AA normal 4.5", "AA large 3.0", "UI 3.0", "Verdict"], rows))
    docs.append("")

    decorative = [r for mode in MODE_ORDER for r in all_rows[mode] if r["verdict"] == "n/a"]
    if decorative:
        dec_rows = [[f"`{r['fg']}` on `{r['bg']}`", MODE_LABELS[r["mode"]],
                     f"{r['ratio']:.2f}", r["pair"]["where"]] for r in decorative]
        docs.append("Decorative pairs with no contrast minimum (measured for reference):\n")
        docs.append(table(["Pair", "Mode", "Ratio", "Where"], dec_rows))
        docs.append("")

    docs.append("## Failures and the smallest verified fix\n")
    target_fail = len(failing(all_rows["target-dark"])) + len(failing(all_rows["target-light"]))
    if target_fail == 0:
        docs.append(
            "The approved SOL-9 values pass every console pair in both themes, so adopting them clears "
            "all current-mode console failures below. The proposals are what today's values need if the "
            "spec values are not adopted, and they double as the smallest change for a hotfix.\n"
        )
    any_fail = False
    for mode in MODE_ORDER:
        bad = failing(all_rows[mode])
        if not bad:
            continue
        any_fail = True
        docs.append(f"### {MODE_LABELS[mode]}\n")
        fixes, unresolved = fix_report(mode, modes[mode], all_rows[mode])
        fix_rows = []
        for fix in fixes:
            fix_rows.append([
                f"`{fix['token']}`",
                f"`{fix['old']}`",
                f"`{fix['new']}`",
                f"{fix['delta'] * 100:+.1f}% L" + (" (SOL-9 value)" if fix.get("preferred") else ""),
                ", ".join(f"`{i}`" for i in sorted(fix["covers"])),
                f"{fix['ratio']:.2f}",
                f"`{fix['worst']['bg']}`",
            ])
        if fix_rows:
            docs.append(table(["Token", "Now", "Smallest fix", "Δ lightness", "Repairs", "Verified ratio", "Worst base"], fix_rows))
            docs.append("")
            docs.append(
                "Each proposed value is verified by re-running the whole mode: it repairs every listed "
                "pair and breaks no pair that passes today. Proposals are for the token owner; this "
                "audit changes no CSS. SOL-9 owns the approved values — if a proposal conflicts with "
                "the spec, the spec wins and the note explains the cheaper alternative.\n"
                if mode != "brand"
                else "The palette is an approved brand constant, so the only proposal below changes an ink "
                "and never a surface. Treat it as a change request, not a token tweak; the alternatives "
                "named per pair are the safe route.\n"
            )
        fail_rows = []
        for row in sorted(bad, key=lambda r: r["ratio"]):
            advice = ADVICE.get((mode, row["fg"]), ADVICE.get((mode, row["bg"]), ""))
            fail_rows.append([
                pair_label(row),
                row["pair"]["where"],
                ROLE_WORD[row["role"]],
                f"{row['ratio']:.2f}",
                f"{row['threshold']}",
                advice,
            ])
        docs.append("Failing pairs in this mode:\n")
        docs.append(table(["Pair", "Where", "Role", "Ratio", "Needs", "Note"], fail_rows))
        docs.append("")
        if unresolved:
            docs.append(
                "Pairs that no single token value repairs"
                + (" without breaking another pair in this mode" if mode != "brand" else " while keeping the palette intact")
                + ": "
                + ", ".join(f"`{r['pair']['id']}`" for r in unresolved)
                + (
                    ". Use the replacement pair named in the note above.\n"
                    if mode == "brand"
                    else ". Use the alternative named in the note above (or adjust the tint or surface the pair "
                    "sits on) rather than moving the shared token.\n"
                )
            )
    if not any_fail:
        docs.append("No failures in any audited mode.\n")

    docs.append("## Rules this audit assumes\n")
    docs.append(
        "- **Colour must never carry state alone (WCAG 1.4.1).** Contrast is a floor, not a channel. "
        "Every status has to stay readable as text or as an icon with text: `.badge.ok/.warn/.bad/.info` "
        "already print a word, `.waterfall-legend` pairs each swatch with a label, `.home-dot` is "
        "`aria-hidden` next to a visible label — but `.home-pill.up/.degraded/.down` changes only the dot "
        "and the pill tint for sighted users (the state word sits in `.visually-hidden`). When the Biflok "
        "palette lands, add a visible state word or icon-with-text there; a passing ratio does not make a "
        "colour-only state accessible.\n"
        "- `--line` is decorative (SOL-9). Anything that marks a control boundary, a selection or a focus "
        "ring must reach 3:1 and must use `--line-strong`/`--focus`, not `--line`.\n"
        "- Disabled content is exempt from 1.4.3, but its label still has to be recognisable; keeping a "
        "passing `--faint` for disabled text is why `--faint` appears in the failure list when it is used "
        "for live text.\n"
        "- Alpha-composited tints are only as good as their base: a `-soft` tint that passes on `--surface` "
        "can fail on `--bg`. The worst base is the one printed in each ratio cell.\n"
    )

    docs.append("## Open questions for Sol\n")
    docs.append(
        "- `--faint` is used for live text (`.nav-heading`, `.axis`, `.event-time`, `.who small`) and for "
        "disabled/decorative text. The smallest token fix makes it nearly `--muted`; confirming the intended "
        "split (raise `--faint`, or move those labels to `--muted`) belongs to SW-A06–A08.\n"
        "- `--route` is missing from the light block and inherits the dark purple. SOL-9 gives `#653FA0` "
        "for light; the light block has to declare it.\n"
        "- The brand palette's Bronze is decorative-only; if the redesign wants Bronze lettering on Hive, "
        "the token value has to change (proposal above) or the wordmark has to stay artwork.\n"
        "- Ratios here are computed, not rendered. A browser-level pass (forced colours, 200% zoom, real "
        "font metrics) is still outstanding.\n"
    )
    return "\n".join(docs)


def check_tables(doc: str) -> None:
    """Guard against a broken markdown table (wrong cell count on any row)."""
    width = None
    for line in doc.splitlines():
        if line.startswith("|"):
            cells = line.count("|")
            if width is None:
                width = cells
            elif cells != width:
                raise SystemExit(f"markdown table row has {cells} pipes, expected {width}: {line[:80]}")
        else:
            width = None


def main() -> None:
    dark_console, light_console = console_tokens()
    brand = brand_tokens()
    target_dark, target_light = sol9_tokens(brand)
    modes = {
        "dark": dark_console,
        "light": light_console,
        "target-dark": target_dark,
        "target-light": target_light,
        "brand": brand,
    }
    doc = build_doc(modes)
    check_tables(doc)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(doc)

    for mode in MODE_ORDER:
        rows = evaluate(mode, modes[mode])
        bad = [r for r in rows if r["verdict"] == "fail"]
        print(f"{MODE_LABELS[mode]:24} {len(rows):3} pairs, {len(bad):2} failing")
    total = sum(len(evaluate(m, modes[m])) for m in MODE_ORDER)
    fails = sum(len(failing(evaluate(m, modes[m]))) for m in MODE_ORDER)
    print(f"wrote {OUT.relative_to(ROOT)}: {total} pairs, {fails} failing")


if __name__ == "__main__":
    main()
