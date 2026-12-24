// UP-65: the Changes feed and Settings → Prompts. changes-view.ts is imported as code; pages are
// checked as files. Every value is synthetic.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, it } from "node:test";

import { changeTarget, dayKey, dayLabel, groupByDay } from "../src/lib/changes-view.ts";

const root = fileURLToPath(new URL("..", import.meta.url));
const read = (path) => readFileSync(`${root}/${path}`, "utf8");
const now = new Date(2026, 11, 15, 12, 0).getTime();
const at = (day, hour) => new Date(2026, 11, day, hour).toISOString();

describe("changes feed", () => {
  it("labels days the way a person would", () => {
    assert.equal(dayLabel(at(15, 9), now), "Today");
    assert.equal(dayLabel(at(14, 23), now), "Yesterday");
    assert.match(dayLabel(at(11, 8), now), /11 Dec/);
    assert.match(dayLabel(new Date(2025, 0, 2).toISOString(), now), /2025/);
    assert.equal(dayKey(at(15, 0)), "2026-12-15");
  });
  it("groups consecutive changes by day, keeping order", () => {
    const groups = groupByDay([{ id: 3, created_at: at(15, 11) }, { id: 2, created_at: at(15, 8) }, { id: 1, created_at: at(13, 9) }], now);
    assert.deepEqual(groups.map(group => [group.label, group.items.map(item => item.id)]), [["Today", [3, 2]], [groups[1].label, [1]]]);
  });
  it("links each kind to where it is edited", () => {
    assert.equal(changeTarget("automation", "4"), "/hive/automations/4");
    assert.equal(changeTarget("bee", "scout"), "/hive/bees/scout");
    assert.equal(changeTarget("prompt", "conversation.clarify"), "/settings/prompts");
    assert.equal(changeTarget("other", "x"), null);
  });
  it("filters by kind, target and bees, pages with before and undoes with base_rev", () => {
    const page = read("src/pages/hive/changes.tsx");
    assert.match(page, /author_kind: agentsOnly \? "bee"/);
    assert.match(page, /before/);
    assert.match(page, /undoChange\(request/);
    assert.match(read("src/lib/hive.ts"), /to_rev: rev - 1, base_rev: rev/);
  });
});

describe("prompt settings", () => {
  it("saves and resets with base_rev, shows the default beside the override, and reloads on a 409", () => {
    const page = read("src/settings/prompts.tsx");
    assert.match(page, /\{ body: draft, base_rev: row\.rev \}, "PUT"/);
    assert.match(page, /\/reset`, \{ base_rev: row\.rev \}/);
    assert.match(page, /Built-in default/);
    assert.match(page, /Overridden/);
    assert.match(page, /status === 409/);
    assert.match(read("src/settings/index.tsx"), /case "prompts":/);
  });
});
