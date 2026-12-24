# Biflok design guide

How to use the Biflok design system in the console. The normative source is
SOL-9, with the kit notes in
[brand-kit/README.md](../../docs/brand/kit/README.md) and the asset inventory in
inv/assets.md. This guide is the short version: what exists, where it may be
used and who still has to land it.

Written against `redesign` at `24c7108`, where the merge state below was checked. Anything not on that base is marked
**pending** with the task that owns it; re-check `git log origin/redesign` before trusting a pending row. Never
hand-build a pending file from this page: take it from `docs/brand/kit/`.

## 1. Tokens

All colour tokens live in `web/src/style.css`: dark defaults in `:root`, light overrides in
`:root[data-theme="light"]`. Only colour values change in the redesign. Size, spacing, radius, breakpoint, shadow and
animation tokens (`--r-sm|md|lg`, `--s-1`…`--s-8`, `--fs-xs`…`--fs-xl`, `--bp-sm|lg`, `--shadow`, `--sidebar`,
`--mono`) keep their current values.

**Merge state:** SW-A06 (palette constants), SW-A07 (dark block) and SW-A08 (light block) are **not** merged on this
base. Every value below is therefore from SOL-9 and is **pending** those three tasks; today's `style.css` still
carries the pre-redesign palette (`--bg` `#0f1319` / `#f4f5f7`, `--accent` `#f0b456` / `#b9740f`, no `--focus`, dark
`--route` only). Read `style.css` rather than this table once they land.

### 1.1 Palette constants — owner SW-A06

| Token | Value | Use |
| --- | --- | --- |
| `--biflok-honey` | `#EAB353` | Brand and dark selected/primary state |
| `--biflok-bronze` | `#B67A32` | Decorative artwork |
| `--biflok-teal` | `#43C9BA` | Dark info and focus |
| `--biflok-hive` | `#0C252B` | Dark page background |
| `--biflok-cream` | `#FFF1D2` | Dark foreground |

### 1.2 Theme assignment — owners SW-A06 / A07 / A08

| Token | Dark | Light | Where it may appear |
| --- | --- | --- | --- |
| `--bg` | `var(--biflok-hive)` | `#FAF8F2` | Page ground behind every view. |
| `--surface` | `#15383E` | `#FFFCF5` | Sidebar, cards, dialogs, the command palette. |
| `--raised` | `#1C4147` | `#F4EEDF` | Hover fills, chips, avatar and icon tiles above a surface. |
| `--sunken` | `#081C21` | `#F0E7D5` | Wells: `pre`/`code` blocks, inset rows, palette field. |
| `--field` | `#0F2C32` | `#FFFFFF` | Input, textarea and select backgrounds only. |
| `--line` | `#345258` | `#DDD2BB` | Decorative separators (see §2). |
| `--line-strong` | `#809D9D` | `#6A7773` | Interactive boundaries (see §2). |
| `--text` | `var(--biflok-cream)` | `#153034` | Body copy and headings. |
| `--muted` | `#BDD0CE` | `#435959` | Secondary labels, nav items, metadata. |
| `--faint` | `#ADBFC0` | `#506160` | Meta, placeholders, disabled labels — keep them legible. |
| `--accent` | `var(--biflok-honey)` | `#81500E` | Primary and selected fills, links, selected nav. |
| `--accent-ink`, `--accent-ink-strong` | `#241704` | `#FFFFFF` | Text and icons on an `--accent` fill only. |
| `--ok` | `#89D4A8` | `#196444` | Success text and icons. |
| `--warn` | `#FFD08A` | `#794409` | Warning text and icons. |
| `--bad` | `#FFA29D` | `#9E292B` | Failure text and icons. |
| `--info` | `var(--biflok-teal)` | `#14635C` | Informational text and icons. |
| `--route` | `#CFB5FC` | `#653FA0` | Routing bars and their legend in the trace waterfall only. |
| `--focus` | `var(--biflok-teal)` | `#14635C` | `:focus-visible` rings and field outlines. |

`--accent-ink` and `--accent-ink-strong` currently hold different values (`#1d1404` / `#1a1408` dark); SOL-9 collapses
both to `#241704` / `#FFFFFF`. `--focus` does not exist yet — SW-A11 adds it and uses it in the global
`:focus-visible` rule, which today still rings with `--accent`.

### 1.3 Status tints

One `-soft` token per status, all derived, never hand-picked:

```css
--accent-soft: color-mix(in srgb, var(--accent) 13%, transparent);
--ok-soft:     color-mix(in srgb, var(--ok) 13%, transparent);
--warn-soft:   color-mix(in srgb, var(--warn) 13%, transparent);
--bad-soft:    color-mix(in srgb, var(--bad) 13%, transparent);
--info-soft:   color-mix(in srgb, var(--info) 13%, transparent);   /* dark: 9% for info */
```

Light uses 10% for all five. Tints are for badge and alert fills behind their own status text, not for page-level
grounds. Because they are translucent, check contrast against the composited result, not against `--surface`.

## 2. Usage rules

- **One ground per layer.** `--bg` is the page, `--surface` a panel, `--raised` something sitting on that panel,
  `--sunken` a well inside it, `--field` an input. Text and icons sit on one of these; check the pair in the selector
  it actually renders in, not in the abstract.
- **`--line` is decorative; `--line-strong` is interactive.** `--line` is a hairline separator for panels, tables and
  `pre` frames, is not required to meet the 3:1 non-text target, and must never be the only boundary of anything a
  user can click, type in or focus. Controls, dialogs, `kbd` chips and focusable containers use `--line-strong`.
- **Status is never carried by colour alone.** Every `--ok`/`--warn`/`--bad`/`--info` use needs a readable label, an
  icon with accompanying text, or another visible cue. Keep the roles and accessible labels in the existing
  primitives: `StatusMessage` in `web/src/ui/status.tsx` sets `role="alert"` for warn and error and `status`
  otherwise, and that must survive restyling.
- **Accent is for the live/primary thing.** An `--accent` fill takes `--accent-ink` for its label. As text it is the
  token value for the theme — Honey on dark, `#81500E` on light — so never hand-pick `--biflok-honey` for light
  text.
- **Decorative colour stays decorative.** `--biflok-bronze` is artwork only. It is not a text, border or status
  colour, and it does not replace `--accent`.
- **`--route` is waterfall-specific.** Trace routing bars and their legend use it; it is not a general series colour.
- **Disabled content** uses `--faint` plus the native disabled state, with the label still legible.
- **Contrast targets:** 4.5:1 for normal text, 3:1 for large text, focus indicators and meaningful control
  boundaries. SOL-9 records that the selected values give at least 5.43:1 (dark) and 5.54:1 (light) for the main
  status foregrounds on the five plain surfaces, and 9.23:1 / 6.80:1 for primary button text. Those are the spec's
  figures for the chosen values; the measured pair-by-pair table lives in `docs/brand/contrast.md`, owned by SW-A04
  and **pending** on this base. Do not restate numbers as measured until that file exists.
- **Alpha counts.** Badge tints, hover, selected and focus states must be checked after compositing. A browser-level
  contrast audit is still outstanding (SOL-9).

## 3. Do / don't

**Do**

- Keep the bundled `Rethink Sans Variable` stack with `system-ui, sans-serif` as fallback; it is imported in
  `web/src/main.tsx` from `@fontsource-variable/rethink-sans`.
- Use `font-variant-numeric: tabular-nums` on anything that shows a metric, timestamp or count, so columns do not
  jitter.
- Honour `prefers-reduced-motion`: the global reduce rule in `web/src/style.css` turns transitions and animations off
  and new motion must respect it.
- Give every role a text label. A mascot is supporting art, never the identifier, and decorative images keep
  `alt=""` beside a visible label (the 28px `BrandMark` in `web/src/shell/brand.tsx` already does this).
- Use the honeycomb pattern sparingly: headers and empty states only.
- Self-host every asset; ship from the repo, not a CDN.
- Use tokens, not literal hex, in components and CSS.

**Don't**

- No queen, crown or hierarchy imagery. The mark is three equal peers around a shared cell, not a ruler and
  subordinates.
- Don't use the reference board as UI. `docs/brand/kit/reference/` is inspiration; its generated text is
  inaccurate and it is not the implementation spec.
- Don't put the high-contrast honeycomb pattern behind text, `pre`/log blocks or dense tables; it is a sparse
  background only.
- Don't use a mascot instead of a text label, and don't rely on colour alone for a state.
- No new fonts. No remote or third-party fonts, images or icon sets.
- Don't use `--line` as the sole boundary of an interactive control (see §2).
- Don't run `tools/make_icons.py` blind after the redesign (see §5).
- Don't point at `docs/brand/` files that are still pending as if they were shipped assets.

## 4. Asset map

The source art is in `docs/brand/kit/`.

| File | Used for |
| --- | --- |
| `web/brand/mark.svg` | Product mark |
| `web/brand/{wordmark,stacked}-{dark,light}.svg` | Horizontal and stacked lockups |
| `web/brand/mark-monochrome-{dark,light}.svg` | Single-colour lockups |
| `web/src/assets/biflok-mark-simple.svg` | Console and sign-in mark |
| `web/public/favicon-{16,32,48}.png`, `favicon.ico` | Tab and bookmark icons |
| `web/public/icon-{192,512}.png` | PWA install icons |
| `web/public/icon-maskable-{192,512}.png` | Maskable install icons with art inside the 40% safe radius |
| `web/public/apple-touch-icon.png` | iOS home screen |
| `web/src/assets/mascots/*.svg` | Empty states and role art |
| `web/src/ui/honeycomb.tsx` | Sparse headers and empty states |
| `docs/brand/github-social.{png,svg}` | README and repository social artwork |
| [contrast.md](contrast.md) | Calculated token contrast ratios |
| [render-check.png](render-check.png) | Asset render sheet at 16–512px |

`web/brand/` is build-time only: `deploy/Dockerfile` copies `web/index.html`, `web/public` and `web/src`, so nothing
there is served at runtime. Assets reachable by the console must live under `web/src` or `web/public`.

## 5. Maintenance

### Icons

The tab icons use `logos/mark-simple.svg`. PWA and Apple icons use `icons/app-source.svg`. The opaque maskable and Apple icons use Hive. The manifest uses Hive for its fixed launch colors, and the browser page reads its theme color from the current `--bg` token. The PNGs in `web/brand/` are the inputs and output of the historical `tools/make_icons.py` workflow. Running that workflow will replace the active icons with the retired pre-redesign artwork.

### Render check

`tools/render_check.py` produces the [render sheet](render-check.png) with transparent, light and dark backgrounds at 16/32/48/64/128/192/512px. Re-run the same matrix after an icon or logo change. Wordmarks use the SVG's Inter/system font stack, so text metrics can vary by viewer.

### Source-of-truth notes

- `docs/brand/kit/design/tokens.css` is kit reference material, not the app token source. It diverges from
  SOL-9 (`--biflok-muted` `#A6BDBD` vs `--muted` `#BDD0CE`, `--biflok-lightTeal` `#16776E` vs light `--info`
  `#14635C`). SOL-9 wins; do not copy that file into `web/src`.
- SOL-9's asset map still lists `brand-kit/icons/*.svg` role icons for role-specific UI. No SW-A row owns them.
