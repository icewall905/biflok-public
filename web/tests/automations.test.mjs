// UP-63: the Automations pages. automations-view.ts is imported as code; pages are checked as
// files. Every value is synthetic.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, it } from "node:test";

import {
  automationToForm, blueprintToForm, changedFieldsSentence, definitionJson, diffLines, formToFields, formToTrigger,
  grantableTools, minimalPatch, parseDefinitionJson, placeholders, plainSummary, sideBySide, slugify, sortAutomations,
  triggerToForm, triggerWords,
} from "../src/lib/automations-view.ts";

const root = fileURLToPath(new URL("..", import.meta.url));
const read = (path) => readFileSync(`${root}/${path}`, "utf8");
const schedule = (rrule) => ({ type: "schedule", rrule, timezone: "Europe/Copenhagen" });
const saved = {
  id: 4, slug: "daily-search", person_key: "fixture", title: "Daily search", kind: "watch", bee_id: "scout",
  instruction: "Search for new things.", tools: ["web_search"], trigger: schedule("FREQ=DAILY;BYHOUR=9;BYMINUTE=0"),
  condition: "change", match_hint: null, delivery: { mode: "notify", channels: ["matrix:x"], quiet_hours: true },
  budget: null, status: "active", rev: 3,
};

describe("trigger words", () => {
  it("says schedules the way a person would", () => {
    assert.equal(triggerWords(schedule("FREQ=DAILY;BYHOUR=9;BYMINUTE=0")), "Every day at 09:00");
    assert.equal(triggerWords(schedule("FREQ=WEEKLY;BYDAY=MO,TH;BYHOUR=18;BYMINUTE=30")), "Mon and Thu at 18:30");
    assert.equal(triggerWords(schedule("FREQ=WEEKLY;BYDAY=MO,TU,WE;BYHOUR=7")), "Mon, Tue, Wed at 07:00");
    assert.equal(triggerWords(schedule("FREQ=HOURLY;INTERVAL=2")), "Every 2 hours");
    assert.equal(triggerWords(schedule("FREQ=HOURLY")), "Every hour");
    assert.equal(triggerWords(schedule("FREQ=MINUTELY;INTERVAL=15")), "Every 15 minutes");
    assert.equal(triggerWords(schedule("FREQ=YEARLY")), "On a custom schedule");
  });
  it("names manual, webhook and the reserved triggers", () => {
    assert.equal(triggerWords({ type: "manual" }), "Only when you run it");
    assert.equal(triggerWords({ type: "webhook", secret_ref: "k" }), "When its webhook is called");
    assert.match(triggerWords({ type: "mail" }), /coming later/);
    assert.equal(triggerWords(null), "No trigger");
  });
});

describe("trigger builder", () => {
  it("round-trips every preset", () => {
    for (const rule of ["FREQ=DAILY;BYHOUR=9;BYMINUTE=0", "FREQ=WEEKLY;BYDAY=MO,TH;BYHOUR=18;BYMINUTE=30",
      "FREQ=HOURLY;INTERVAL=3", "FREQ=MINUTELY;INTERVAL=15", "FREQ=HOURLY"]) {
      const form = triggerToForm(schedule(rule));
      assert.notEqual(form.preset, "custom", rule);
      assert.equal(formToTrigger(form).trigger.rrule, rule);
    }
    assert.equal(formToTrigger(triggerToForm({ type: "manual" })).trigger.type, "manual");
    assert.equal(formToTrigger(triggerToForm({ type: "webhook", secret_ref: "hive.webhook.x" })).trigger.secret_ref, "hive.webhook.x");
  });
  it("keeps anything it cannot show as a custom RRULE, unchanged", () => {
    const rule = "FREQ=MONTHLY;BYMONTHDAY=1;BYHOUR=8";
    const form = triggerToForm(schedule(rule));
    assert.equal(form.preset, "custom");
    assert.equal(formToTrigger(form).trigger.rrule, rule);
    assert.equal(triggerToForm(schedule("FREQ=DAILY;BYHOUR=8,20")).preset, "custom");
  });
  it("refuses what the server would refuse, in words", () => {
    const base = triggerToForm(schedule("FREQ=MINUTELY;INTERVAL=15"));
    assert.match(formToTrigger({ ...base, every: 2 }).error, /every 5 minutes/);
    assert.match(formToTrigger({ ...base, preset: "weekly", weekdays: [] }).error, /at least one day/);
    assert.match(formToTrigger({ ...base, preset: "custom", rrule: "nonsense" }).error, /RRULE/);
  });
  it("orders weekdays and names a webhook secret after the slug", () => {
    const form = { ...triggerToForm(schedule("FREQ=DAILY;BYHOUR=9;BYMINUTE=0")), preset: "weekly", weekdays: ["FR", "MO"], time: "07:05" };
    assert.equal(formToTrigger(form).trigger.rrule, "FREQ=WEEKLY;BYDAY=MO,FR;BYHOUR=7;BYMINUTE=5");
    assert.equal(formToTrigger({ ...form, preset: "webhook", secretRef: "" }, "build-hook").trigger.secret_ref, "hive.webhook.build-hook");
  });
});

describe("form and patch", () => {
  it("an untouched form makes an empty patch, so Save stays off", () => {
    const form = automationToForm(saved, "Europe/Copenhagen");
    assert.deepEqual(minimalPatch(saved, formToFields(form, saved, saved.slug).fields), {});
  });
  it("a changed title patches only the title and keeps delivery channels", () => {
    const form = { ...automationToForm(saved), title: "Car search", quiet_hours: false };
    const patch = minimalPatch(saved, formToFields(form, saved, saved.slug).fields);
    assert.deepEqual(Object.keys(patch).sort(), ["delivery", "title"]);
    assert.deepEqual(patch.delivery.channels, ["matrix:x"]);
  });
  it("names what is missing", () => {
    const form = automationToForm(saved);
    assert.match(formToFields({ ...form, title: " " }, saved, "x").error, /title/);
    assert.match(formToFields({ ...form, instruction: "" }, saved, "x").error, /bee should do/);
    assert.match(formToFields({ ...form, condition: "match", match_hint: "" }, saved, "x").error, /match/);
  });
  it("the JSON view carries only editable fields and refuses others", () => {
    const json = JSON.parse(definitionJson(saved));
    assert.ok(!("id" in json) && !("rev" in json) && !("person_key" in json) && "trigger" in json);
    assert.match(parseDefinitionJson("{").error, /not valid JSON/);
    assert.match(parseDefinitionJson("[]").error, /object/);
    assert.match(parseDefinitionJson('{"rev": 9}').error, /rev/);
    assert.deepEqual(parseDefinitionJson('{"title": "x"}').fields, { title: "x" });
  });
  it("offers only the tools a bee's grants cover", () => {
    const catalog = [{ id: "web_search" }, { id: "web.fetch" }, { id: "web.screenshot" }, { id: "mail.read" }];
    assert.deepEqual(grantableTools(catalog, ["web.*", "web_search"]).map(tool => tool.id), ["web_search", "web.fetch", "web.screenshot"]);
    assert.deepEqual(grantableTools(catalog, []), []);
  });
});

describe("words and lists", () => {
  it("summarises an automation in one sentence", () => {
    assert.equal(plainSummary(saved, "Scout"), "Scout runs every day at 09:00 and tells you when there is something new.");
    assert.equal(plainSummary({ ...saved, trigger: { type: "manual" }, delivery: { mode: "silent" } }, "Scout"),
      "Scout runs only when you start it and keeps the result quietly.");
  });
  it("puts what needs you first", () => {
    const items = [{ id: 1, status: "paused" }, { id: 2, status: "active" }, { id: 3, status: "needs_you" }];
    assert.deepEqual(sortAutomations(items).map(item => item.id), [3, 2, 1]);
  });
  it("makes valid slugs from any title", () => {
    assert.equal(slugify("Søg efter bil, Ærø!"), "sog-efter-bil-aero");
    assert.match(slugify("2 cats"), /^[a-z][a-z0-9-]+$/);
    assert.equal(slugify("!!!"), "a");
  });
  it("blueprints fill the form and leave their gaps visible", () => {
    const form = blueprintToForm({ key: "price_drop", title: "A price to watch", instruction: "Read {item} at {url}.",
      tools: ["web.fetch"], rrule: "FREQ=DAILY;BYHOUR=9;BYMINUTE=0", condition: "change", kind: "watch", bee_id: "scout" });
    assert.equal(form.trigger.preset, "daily");
    assert.deepEqual(placeholders(form.instruction), ["item", "url"]);
    assert.equal(blueprintToForm({ key: "blank", title: "Blank", instruction: "", tools: [], rrule: null,
      condition: "change", kind: "custom", bee_id: "worker" }).trigger.preset, "manual");
  });
});

describe("diffs", () => {
  const text = "--- previous:instruction\n+++ current:instruction\n@@ -1,2 +1,2 @@\n same\n-old line\n+new line\n+extra";
  it("parses unified diffs and pairs lines side by side", () => {
    assert.deepEqual(diffLines(text).map(line => line.kind), ["file", "file", "hunk", "ctx", "del", "add", "add"]);
    assert.deepEqual(sideBySide(diffLines(text)), [
      { left: null, right: null, kind: "hunk" },
      { left: "same", right: "same", kind: "same" },
      { left: "old line", right: "new line", kind: "changed" },
      { left: null, right: "extra", kind: "changed" },
    ]);
    assert.deepEqual(diffLines(null), []);
  });
  it("says which fields changed", () => {
    assert.equal(changedFieldsSentence(["instruction", "trigger"]), "Changed the instruction and schedule.");
    assert.equal(changedFieldsSentence([]), "No visible change.");
  });
});

describe("the Automations pages", () => {
  const edit = read("src/pages/hive/automations/edit.tsx");
  const client = read("src/lib/automations.ts");
  it("saves with base_rev after a dry-run check and shows who changed it on a 409", () => {
    assert.match(client, /\{ base_rev: baseRev, patch \}, "PATCH"/);
    assert.match(edit, /if \(!await check\(\)\) return;\s*await updateAutomation\(request, automation\.id, automation\.rev/);
    assert.match(edit, /Changed by \{whoName\}/);
    assert.match(edit, />Reload</);
    assert.match(edit, />View diff</);
    assert.match(edit, /useLeaveGuard\(dirty && !saving\)/);
  });
  it("has the four detail tabs and the blueprint picker with Describe it", () => {
    const shared = read("src/pages/hive/automations/shared.tsx");
    for (const tab of ["Overview", "Edit", "Runs", "History"]) assert.ok(shared.includes(`label: "${tab}"`), tab);
    assert.match(read("src/pages/hive/automations/new.tsx"), /Describe it/);
  });
  it("only reveals a webhook secret once", () => {
    assert.match(edit, /won&apos;t be shown again/);
  });
});
