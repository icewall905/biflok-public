// UP-64: the Bees pages. bees-view.ts is imported as code; pages are checked as files.
// Every value is synthetic.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, it } from "node:test";

import {
  BEE_ID_PATTERN, beeToForm, coveredBy, extraGrants, formToBeeFields, groupTools, minimalBeePatch, newBeeId,
  promptChanges, templateToForm,
} from "../src/lib/bees-view.ts";

const root = fileURLToPath(new URL("..", import.meta.url));
const read = (path) => readFileSync(`${root}/${path}`, "utf8");
const scout = {
  id: "scout", name: "Scout", role: "scout", mascot: "scout", accent: "teal", description: "Searches the web.",
  skills: ["Search", "Sources"], prompt: "You are Scout.\nName every source.", model_role: "primary",
  tool_grants: ["web_search", "web.*"], budget: { max_seconds: 60, max_output_tokens: 2048, max_tool_calls: 6 },
  colony_role: "scout", owner_person: null, enabled: true, seeded_from: "scout", rev: 2,
};

describe("bee form", () => {
  it("an untouched form makes an empty patch", () => {
    assert.deepEqual(minimalBeePatch(scout, formToBeeFields(beeToForm(scout), scout).fields), {});
  });
  it("pads skills to three slots and drops blanks on save", () => {
    const form = beeToForm(scout);
    assert.deepEqual(form.skills, ["Search", "Sources", ""]);
    const patch = minimalBeePatch(scout, formToBeeFields({ ...form, skills: ["Search", "", "Maps"] }, scout).fields);
    assert.deepEqual(patch, { skills: ["Search", "Maps"] });
  });
  it("keeps budget fields the form doesn't show and patches only what changed", () => {
    const patch = minimalBeePatch(scout, formToBeeFields({ ...beeToForm(scout), budget_seconds: 90 }, scout).fields);
    assert.deepEqual(patch, { budget: { max_seconds: 90, max_output_tokens: 2048, max_tool_calls: 6 } });
  });
  it("turns an empty colony role into null and names missing fields", () => {
    const form = { ...beeToForm(scout), colony_role: "" };
    assert.equal(formToBeeFields(form, scout).fields.colony_role, null);
    assert.match(formToBeeFields({ ...form, name: " " }, scout).error, /name/);
    assert.match(formToBeeFields({ ...form, description: "" }, scout).error, /what the bee does/);
  });
});

describe("tool grants", () => {
  const catalog = [{ id: "web.fetch", access: "read", description: "" }, { id: "lists.add", access: "write", description: "" },
    { id: "web_search", access: "read", description: "" }, { id: "calendar.read", access: "read", description: "" }];
  it("groups the catalog by access, read first, sorted inside", () => {
    assert.deepEqual(groupTools(catalog).map(group => [group.access, group.tools.map(tool => tool.id)]),
      [["read", ["calendar.read", "web.fetch", "web_search"]], ["write", ["lists.add"]]]);
  });
  it("shows wildcards and unknown grants separately, and what a wildcard covers", () => {
    assert.deepEqual(extraGrants(["web_search", "web.*", "gone.tool"], catalog), ["web.*", "gone.tool"]);
    assert.equal(coveredBy(["web.*"], "web.fetch"), "web.*");
    assert.equal(coveredBy(["web.*"], "web_search"), null);
    assert.equal(coveredBy(["hive.*"], "hive"), "hive.*");
  });
});

describe("new bees", () => {
  it("makes a free, valid id from the name", () => {
    assert.equal(newBeeId("Scout 2", ["scout"]), "scout-2");
    assert.equal(newBeeId("Scout", ["scout", "scout-2"]), "scout-3");
    assert.equal(newBeeId("Køkken", []), "kokken");
    assert.ok(BEE_ID_PATTERN.test(newBeeId("9 lives", [])));
    assert.ok(BEE_ID_PATTERN.test(newBeeId("", [])));
  });
  it("a template starts renamed and on; Custom starts blank with no tools", () => {
    const form = templateToForm(scout);
    assert.equal(form.name, "Scout 2");
    assert.deepEqual(form.tool_grants, scout.tool_grants);
    const blank = templateToForm(null);
    assert.equal(blank.role, "custom");
    assert.deepEqual(blank.tool_grants, []);
  });
  it("compares a prompt with its template line by line", () => {
    assert.deepEqual(promptChanges("You are Scout.\nBe brief.\nName every source.", scout.prompt),
      [{ kind: "same", text: "You are Scout." }, { kind: "add", text: "Be brief." }, { kind: "same", text: "Name every source." }]);
    assert.deepEqual(promptChanges("x", "y").map(line => line.kind).sort(), ["add", "del"]);
  });
});

describe("the Bees pages", () => {
  it("saves with base_rev and shows who changed the bee on a 409", () => {
    const edit = read("src/pages/hive/bees/edit.tsx");
    assert.match(read("src/lib/bees.ts"), /\{ base_rev: baseRev, patch \}, "PATCH"/);
    assert.match(edit, /updateBee\(request, bee\.id, bee\.rev, patch/);
    assert.match(edit, /Changed by \{whoName\}/);
    assert.match(edit, /useLeaveGuard\(dirty && !saving\)/);
  });
  it("offers Reset to template and a live or table list", () => {
    assert.match(read("src/pages/hive/bees/form.tsx"), /Reset to template/);
    const list = read("src/pages/hive/bees/list.tsx");
    assert.match(list, /<HiveStage /);
    assert.match(list, /bees-table/);
  });
});
