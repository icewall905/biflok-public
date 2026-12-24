// UP-62: the Hive page. hive-view.ts is imported as code (layout math and words); the page and
// its client are checked as files. Every payload is synthetic.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, it } from "node:test";

import {
  beeLine, changeSentence, clockTime, combColumns, combRows, hiveStatus, relativeTime, roleName, runOutcome,
} from "../src/lib/hive-view.ts";

const root = fileURLToPath(new URL("..", import.meta.url));
const read = (path) => readFileSync(`${root}/${path}`, "utf8");
const now = Date.parse("2026-12-15T12:00:00Z");

describe("honeycomb layout", () => {
  it("fits as many cells as the width allows, never fewer than one", () => {
    assert.equal(combColumns(1000, 176, 10), 5);
    assert.equal(combColumns(176, 176, 10), 1);
    assert.equal(combColumns(0, 176, 10), 1);
    assert.equal(combColumns(100, 176, 10), 1);
  });

  it("alternates wide and offset rows in reading order", () => {
    assert.deepEqual(combRows(12, 5), [
      { start: 0, end: 5, offset: false },
      { start: 5, end: 9, offset: true },
      { start: 9, end: 12, offset: false },
    ]);
  });

  it("handles zero, one and a single column without looping", () => {
    assert.deepEqual(combRows(0, 4), []);
    assert.deepEqual(combRows(1, 4), [{ start: 0, end: 1, offset: false }]);
    assert.deepEqual(combRows(3, 1).map(row => [row.start, row.end, row.offset]), [[0, 1, false], [1, 2, false], [2, 3, false]]);
  });

  it("covers every cell exactly once", () => {
    for (let count = 0; count < 40; count++) {
      for (let columns = 1; columns < 7; columns++) {
        const rows = combRows(count, columns);
        assert.equal(rows.reduce((sum, row) => sum + row.end - row.start, 0), count);
        rows.forEach((row, index) => index && assert.equal(row.start, rows[index - 1].end));
      }
    }
  });
});

describe("bee line", () => {
  it("says what a running bee is doing, or that it is working", () => {
    assert.equal(beeLine({ state: "running", text: "Checking 3 car sites", automations: 1 }, now), "Checking 3 car sites");
    assert.equal(beeLine({ state: "running", text: "", automations: 1 }, now), "Working on it…");
    assert.equal(beeLine({ state: "running", text: "Last time's result", automation_title: "Car search", automations: 1 }, now), "Car search");
  });
  it("asks for a look when a bee needs you", () => {
    assert.equal(beeLine({ state: "needs_you", text: "Failed 3×", automations: 1 }, now), "Needs a look: Failed 3×");
    assert.match(beeLine({ state: "needs_you", text: "", automations: 1 }, now), /take a look/);
  });
  it("shows the next run, the last result or a resting line for idle bees, never empty", () => {
    assert.match(beeLine({ state: "idle", text: "", next_run_at: "2026-12-15T13:30:00Z", automations: 1 }, now), /^Next: \d\d:\d\d$/);
    assert.equal(beeLine({ state: "idle", text: "Found 2", automations: 1 }, now), "Last: Found 2");
    assert.equal(beeLine({ state: "idle", text: "", automations: 2 }, now), "Resting between jobs");
    assert.equal(beeLine({ state: "idle", text: "", automations: 0 }, now), "Ready when you are");
    assert.equal(beeLine({ state: "bogus", text: "", automations: 0 }, now), "Ready when you are");
  });
  it("trims long text to one tidy line", () => {
    const line = beeLine({ state: "done", text: `${"word ".repeat(40)}\n\nend`, automations: 1 }, now);
    assert.ok(line.length <= 80 && line.endsWith("…") && !line.includes("\n"));
  });
});

describe("words", () => {
  it("relative times read naturally both ways", () => {
    assert.equal(relativeTime("2026-12-15T11:59:40Z", now), "just now");
    assert.equal(relativeTime("2026-12-15T11:55:00Z", now), "5 min ago");
    assert.equal(relativeTime("2026-12-15T09:00:00Z", now), "3 h ago");
    assert.equal(relativeTime("2026-12-17T12:00:00Z", now), "in 2 d");
    assert.equal(relativeTime(null, now), "");
  });
  it("clock time is a bare time today and a date further out", () => {
    assert.match(clockTime("2026-12-15T12:30:00Z", now), /^\d\d:\d\d$/);
    assert.match(clockTime("2027-02-01T09:00:00Z", now), /Feb/);
  });
  it("change sentences name the author and the target", () => {
    const bees = new Map([["bee-1", "Scout"]]);
    assert.deepEqual(changeSentence({ type: "change", id: 1, kind: "automation", ref: "4", rev: 5, op: "update",
      author_kind: "bee", author_ref: "bee-1", title: "Daily auto-search", undoable: true, at: "" }, bees),
    { who: "Scout", verb: "changed", what: "Daily auto-search" });
    assert.equal(changeSentence({ type: "change", id: 2, kind: "bee", ref: "bee-1", rev: 2, op: "revert",
      author_kind: "person", author_ref: "hugo", undoable: false, at: "" }, bees).verb, "undid a change to");
    assert.equal(changeSentence({ type: "change", id: 3, kind: "prompt", ref: "x", rev: 1, op: "create",
      author_kind: "token", undoable: false, at: "" }, bees).who, "An API token");
  });
  it("run outcomes have words and tones", () => {
    assert.deepEqual(runOutcome("success"), { label: "Finished", tone: "ok" });
    assert.deepEqual(runOutcome("budget_exceeded"), { label: "Ran out of budget", tone: "bad" });
  });
  it("the status pill puts Pause all first, then what needs you", () => {
    const counts = { bees: 3, automations: 2, runs_today: 1, changes_today: 0, needs_you: 2 };
    assert.deepEqual(hiveStatus({ paused: true, counts }), { label: "Paused", tone: "warn" });
    assert.deepEqual(hiveStatus({ paused: false, counts }), { label: "2 need you", tone: "bad" });
    assert.deepEqual(hiveStatus({ paused: false, counts: { ...counts, needs_you: 0 } }), { label: "Colony running", tone: "ok" });
    assert.equal(hiveStatus(null).label, "Connecting…");
    assert.equal(roleName("scout"), "Scout");
  });
});

describe("the Hive page", () => {
  const page = read("src/pages/hive/index.tsx");
  const stagePage = read("src/pages/hive/stage.tsx");
  const css = read("src/style.css");
  const activity = read("src/pages/hive/activity.tsx");
  const client = read("src/lib/hive.ts");

  it("polls one endpoint every five seconds while visible and aborts superseded reads", () => {
    assert.match(client, /HIVE_POLL_MS = 5_000/);
    assert.match(client, /"\/hive\/live"/);
    assert.match(client, /document\.visibilityState === "visible"/);
    assert.match(client, /inflight\.current\?\.abort\(\)/);
  });

  it("guards Undo with base_rev and Pause all behind a confirmation", () => {
    assert.match(client, /to_rev: rev - 1, base_rev: rev/);
    assert.match(page, /<ConfirmButton[^>]*onConfirm=\{\(\) => void togglePause\(true\)\}/);
    assert.match(client, /"\/hive\/pause", \{ paused \}, "PUT"/);
  });

  it("has every section the plan asks for", () => {
    for (const piece of ["hive-head", "<HiveStage", "hive-counters", "Recent activity", "<HealthStrip", "Ask Biflok",
      "Your hive is quiet. Ask me to set something up."]) {
      assert.ok(page.includes(piece), `${piece} missing`);
    }
    for (const chip of ["Create an automation", "What is everyone doing?", "Change my morning brief", "Pause everything tonight"]) {
      assert.ok(page.includes(chip), `${chip} chip missing`);
    }
  });

  it("links every counter to its list", () => {
    assert.match(page, /COUNTERS\.map\(counter => <Link key=\{counter\.key\} to=\{counter\.to\}/);
  });

  it("names every bee link with its job and what it is doing, and keeps an Add bee cell", () => {
    assert.match(stagePage, /aria-label=\{`\$\{bee\.name\}, \$\{jobLine\(bee\)\}\. Working now: \$\{doing\(bee\)\}`\}/);
    assert.match(stagePage, /\. Resting\. /);
    assert.match(stagePage, /role="list" aria-label="Resting bees"/);
    assert.match(stagePage, /aria-label="Add bee: start from a role or describe it"/);
  });

  it("keeps bees still under reduced motion", () => {
    assert.match(stagePage, /prefers-reduced-motion: reduce/);
    assert.match(css, /prefers-reduced-motion: reduce\) \{ \.stage-out \.stage-hover \{ animation: none/);
  });

  it("announces Undo results politely and names each Undo button", () => {
    assert.match(activity, /role="status" aria-live="polite"/);
    assert.match(activity, /aria-label=\{`Undo: /);
  });
});
