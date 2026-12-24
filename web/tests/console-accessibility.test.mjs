import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { describe, it } from "node:test";

const source = path => readFileSync(new URL(`../src/${path}`, import.meta.url), "utf8");

const OWNED_PAGES = [
  "pages/colony/index.tsx",
  "pages/colony/details.tsx",
  "pages/colony/data-state.tsx",
  "pages/missions/index.tsx",
  "pages/missions/detail.tsx",
  "pages/missions/controls.tsx",
  "pages/missions/trace.tsx",
  "pages/home/colony.tsx",
];

describe("console accessibility styling", () => {
  it("keeps focus-visible rules for the new console controls in both themes", () => {
    const css = source("style.css");
    assert.match(css, /:focus-visible \{ outline: 2px solid var\(--focus, #FFD978\); outline-offset: 2px; \}/);
    assert.match(css, /:root\[data-theme\^="light"\] :focus-visible \{ outline-color: var\(--focus, #14635C\); \}/);
    assert.match(css, /\.mission-controls:focus:not\(:focus-visible\) \{ outline: none; \}/);
    assert.doesNotMatch(css, /\.mission-controls:focus \{ outline: none; \}/);
    for (const selector of [
      ".colony-assignment-grid .secondary:focus-visible",
      ".colony-assignments-table-wrap .secondary:focus-visible",
      ".colony-slot-details-close:focus-visible",
      ".colony-slot-details a:focus-visible",
      ".missions-goal a:focus-visible",
      ".missions-pagination button:focus-visible",
      ".mission-controls button:focus-visible",
      ".mission-controls-dialog:focus-visible",
    ]) {
      assert.ok(css.includes(selector), `${selector} keeps a visible focus ring`);
    }
    assert.match(css, /@media \(prefers-reduced-motion: reduce\)/);
  });
});

describe("console keyboard and live-region source checks", () => {
  it("never uses autofocus, positive tabindex or assertive duplicate regions", () => {
    for (const file of OWNED_PAGES) {
      const text = source(file);
      assert.doesNotMatch(text, /autoFocus|\.autofocus\b/, `${file} has no autofocus`);
      assert.doesNotMatch(text, /tabIndex=\{\s*(?:[1-9]|0)\s*\}/, `${file} has no positive or zero tabindex`);
      assert.doesNotMatch(text, /aria-live="assertive"/, `${file} uses polite live regions only`);
      assert.doesNotMatch(text, /role="alert"/, `${file} routes alerts through StatusMessage or DataState`);
      assert.doesNotMatch(text, /role="button"/, `${file} uses native buttons`);
    }
    for (const file of ["pages/colony/index.tsx", "pages/colony/details.tsx", "pages/missions/index.tsx",
      "pages/missions/detail.tsx", "pages/missions/trace.tsx", "pages/home/colony.tsx"]) {
      assert.doesNotMatch(source(file), /\sonKeyDown=\{/, `${file} leaves native keyboard behaviour intact`);
    }
    assert.match(source("pages/missions/controls.tsx"), /onKeyDown=\{handleDialogKeyDown\}/);
    assert.match(source("pages/missions/controls.tsx"), /document\.addEventListener\("keydown", onDocumentKeyDown\)/);
    assert.match(source("pages/colony/details.tsx"), /document\.addEventListener\("keydown", onKeyDown\)/);
  });

  it("keeps aria-current only on the trace's real frontier", () => {
    for (const file of ["pages/colony/index.tsx", "pages/colony/details.tsx", "pages/missions/index.tsx",
      "pages/missions/detail.tsx", "pages/home/colony.tsx"]) {
      assert.doesNotMatch(source(file), /aria-current/, `${file} has no false current item`);
    }
    const trace = source("pages/missions/trace.tsx");
    assert.equal((trace.match(/aria-current=\{/g) ?? []).length, 1);
    assert.match(trace, /aria-current=\{current \? "step" : undefined\}/);
  });

  it("announces dynamic status through mounted polite status regions", () => {
    assert.match(source("pages/colony/data-state.tsx"), /role="status" aria-live="polite" aria-atomic="true"/);
    assert.match(source("pages/colony/data-state.tsx"), /export function StatusNote/);
    assert.match(source("pages/missions/index.tsx"), /<StatusNote text=\{summary\}/);
    assert.match(source("pages/missions/index.tsx"), /<p className="missions-count">/);
    assert.match(source("pages/missions/trace.tsx"), /role="status" aria-live="polite" aria-atomic="true"/);
    assert.match(source("pages/missions/controls.tsx"),
      /mission-controls-busy" role="status" aria-live="polite" aria-atomic="true"/);
  });
});
