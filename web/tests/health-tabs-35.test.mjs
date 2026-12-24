// HB-35: Health Routines, Connections, Memory and Activity tabs. JSX via Vite's SSR loader; all
// fixtures synthetic and no network runs.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { after, before, describe, it } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

globalThis.location ??= { hash: "", search: "", protocol: "http:" };
globalThis.window ??= { addEventListener() {}, removeEventListener() {} };
const root = fileURLToPath(new URL("..", import.meta.url));
const read = path => readFileSync(`${root}/${path}`, "utf8");
const eq = assert.equal, deep = assert.deepEqual, ok = assert.ok, noop = () => undefined;
let server, routines, connections, memory, activity, overview, tabs, api;

before(async () => {
  server = await createServer({ root, configFile: false, logLevel: "error", appType: "custom",
    server: { middlewareMode: true, ws: false }, optimizeDeps: { noDiscovery: true, include: [] } });
  routines = await server.ssrLoadModule("/src/pages/health/routines.tsx");
  connections = await server.ssrLoadModule("/src/pages/health/connections.tsx");
  memory = await server.ssrLoadModule("/src/pages/health/memory.tsx");
  activity = await server.ssrLoadModule("/src/pages/health/activity.tsx");
  overview = await server.ssrLoadModule("/src/pages/health/overview.tsx");
  tabs = await server.ssrLoadModule("/src/pages/health/tabs.tsx");
  api = await server.ssrLoadModule("/src/lib/api.ts");
});
after(async () => { await server?.close(); });

const routine = (over = {}) => ({ id: 1, person_key: "ada", routine: "morning", enabled: true, at_time: "09:00:00",
  weekday: null, config: {}, delivery: "notify", last_run_at: "2026-12-20T08:00:00Z",
  last_ok_at: "2026-12-20T08:00:00Z", last_status: "ok", last_error: null, failures: 0, version: 2, ...over });
const connectionsResult = {
  healthhub: { ok: true, message: "Connected.", subject: "@ada:test" },
  lifehub_mcp: { ok: false, message: "Not connected." }, home_assistant: { ok: true, message: "Home Assistant is configured." },
  pantry: { ok: false, message: "Not connected." }, recipes: { ok: false, message: "Not connected." },
  calendar: { ok: false, message: "Not connected." }, weather: { ok: false, message: "Not connected." },
  matrix_room: { ok: false, message: "Not connected." },
};
const hooked = { name: "reshuffle", methods: ["PUT", "POST"], path: "/hooks/health/reshuffle",
  url: "https://b.example/hooks/health/reshuffle", configured: true, rotated_at: "2026-12-21T09:00:00Z" };
const htmlOf = (component, props) => renderToStaticMarkup(createElement(component, props));

describe("Health routines", () => {
  it("validates config per routine and parses drafts like the backend", () => {
    eq(routines.validateRoutineConfig("cycle", { auto_log: true }), "");
    assert.match(routines.validateRoutineConfig("cycle", { auto_log: "yes" }), /auto_log/);
    assert.match(routines.validateRoutineConfig("cycle", { nope: 1 }), /no setting called nope/);
    assert.match(routines.validateRoutineConfig("evening", { x: 1 }), /has no settings/);
    assert.match(routines.validateRoutineConfig("morning", { last_weighin_at: "2026-12-20 08:00" }), /timezone/);
    eq(routines.validateRoutineConfig("morning", { last_weighin_at: "2026-12-20T08:00:00Z" }), "");
    assert.match(routines.validateRoutineConfig("reminders", { grace_min: -1 }), /grace_min/);
    eq(routines.validateRoutineConfig("reminders", { grace_min: 0 }), "");
    assert.match(routines.validateRoutineConfig("sync_pebble", { base_url: "x".repeat(256) }), /base_url/);
    assert.match(routines.validateRoutineConfig("finalise", { days: 0 }), /days/);
    assert.match(routines.validateRoutineConfig("track_guard", { last_fired: { gap: "2026-02-31" } }), /last_fired/);
    eq(routines.validateRoutineConfig("track_guard", { last_fired: { gap: "2026-02-28" } }), "");
    assert.match(routines.validateRoutineConfig("dinner", []), /JSON object/);
    ok(routines.parseRoutineConfigText("cycle", "").config !== null);
    assert.match(routines.parseRoutineConfigText("cycle", "{bad").error, /valid JSON/);
    const draft = routines.toRoutineDraft(routine({ config: { grace_min: 2 } }));
    deep([draft.at_time, draft.weekday, draft.delivery, draft.version], ["09:00", "", "notify", 2]);
    deep(routines.parseRoutineDraft("reminders", { ...draft, weekday: "6", at_time: "07:05" }).errors, {});
    eq(routines.routineScheduleText({ at_time: "09:00:00", weekday: 6, delivery: "silent" }), "Sunday 09:00 · silent");
    eq(routines.routineScheduleText({ at_time: null, weekday: null, delivery: "silent" }), "Interval · silent");
    eq(routines.routineConfigSummary({}), "—"); eq(routines.routineConfigSummary({ auto_log: false }), "auto_log: false");
    const bad = routines.parseRoutineDraft("reminders", { ...draft, at_time: "25:00", weekday: "9", delivery: "x", configText: "[]" });
    deep(Object.keys(bad.errors).sort(), ["at_time", "config", "delivery", "weekday"]);
  });

  it("patches only changed fields, keeps user edits on 409 and maps 422", async () => {
    const base = routines.toRoutineDraft(routine());
    const nextDraft = { ...base, enabled: false, at_time: "10:30", weekday: "2", delivery: "silent", configText: '{"grace_min": 4}' };
    deep(routines.routinePatch(base, nextDraft, { grace_min: 4 }),
      { version: 2, enabled: false, at_time: "10:30", weekday: 2, delivery: "silent", config: { grace_min: 4 } });
    deep(routines.routinePatch(base, base, {}), { version: 2 });
    const merged = routines.mergeRoutineConflict(base, { ...base, at_time: "10:30" },
      routine({ at_time: "11:00:00", weekday: 4, version: 5 }));
    deep([merged.draft.at_time, merged.draft.weekday, merged.draft.version, merged.baseline.at_time, merged.baseline.version],
      ["10:30", "4", 5, "11:00", 5]);
    eq(routines.routineDirty(merged.baseline, merged.draft), true);
    assert.match(routines.mapRoutineProblem(new api.APIError(422, "config auto_log is invalid", 7)).message,
      /config auto_log is invalid \(trace 7\)/);
    deep(Object.keys(routines.mapRoutineProblem(new api.APIError(422, "config bad")).fields), ["config"]);
    deep(Object.keys(routines.mapRoutineProblem(new api.APIError(422, "weekday must be 0-6")).fields), ["weekday"]);
    const calls = [], row = routine(), saved = await routines.saveRoutineDraft({ row, baseline: base,
      draft: { ...base, at_time: "10:00" }, person: "mila", request: (path, body, method) => { calls.push({ path, body, method });
        return Promise.resolve(routine({ at_time: "10:00:00", version: 3 })); } });
    ok(saved.ok); deep(calls, [{ path: "/health/routines/morning?person=mila", body: { version: 2, at_time: "10:00" }, method: "PUT" }]);
    deep([saved.status, saved.draft.version], ["Saved.", 3]);
    const conflictCalls = [], latest = routine({ at_time: "11:00:00", weekday: 4, version: 5 });
    const conflict = await routines.saveRoutineDraft({ row, baseline: base, draft: { ...base, at_time: "10:00" },
      request: (path, _body, method) => { conflictCalls.push(`${method ?? "GET"} ${path}`);
        if (method === "PUT") return Promise.reject(new api.APIError(409, "This row changed since you loaded it"));
        return Promise.resolve([latest]); } });
    ok(!conflict.ok); eq(conflict.conflict, true); assert.match(conflict.notice, /your edits were kept/);
    deep(conflictCalls, ["PUT /health/routines/morning", "GET /health/routines"]);
    deep([conflict.draft.at_time, conflict.draft.weekday, conflict.draft.version], ["10:00", "4", 5]);
    const noChange = [], same = await routines.saveRoutineDraft({ row, baseline: base, draft: base,
      request: (...args) => { noChange.push(args); return Promise.reject(new Error("x")); } });
    ok(same.ok); eq(same.status, "No changes to save."); deep(noChange, []);
  });

  it("loads routines with overview next_due, scopes people and forwards 401", async () => {
    const seen = [], errors = [];
    const result = await routines.loadRoutinesTabData(async path => { seen.push(path);
      if (path.includes("/health/routines")) return [routine(), routine({ id: 2, routine: "weekly", config: {} })];
      return { routines: [{ routine: "morning", enabled: true, last_status: "ok", next_due: "2099-01-01T08:00:00Z" }] };
    }, "mila", error => errors.push(error));
    deep(seen.sort(), ["/health/overview?person=mila", "/health/routines?person=mila"]);
    eq(result.routines[0].next_due, "2099-01-01T08:00:00Z"); eq(result.routines[1].next_due, null); eq(result.problem, "");
    const failed = await routines.loadRoutinesTabData(async path => {
      if (path.includes("/health/routines")) throw new api.APIError(401, "Sign in to continue");
      throw new api.APIError(500, "Overview down");
    }, "", error => errors.push(error));
    eq(failed.routines, undefined); assert.match(failed.problem, /Sign in to continue/);
    assert.match(failed.overviewProblem, /Overview down/); eq(errors.length, 1); eq(errors[0].status, 401);
    const calls = [];
    await overview.runRoutineNow(async (...args) => { calls.push(args); return { status: "ok" }; }, "morning", true, "mila");
    deep(calls, [["/health/routines/morning/run?person=mila", { dry_run: true }, "POST"]]);
  });

  it("renders routines rows, editor, dry-run preview and states", () => {
    const rows = routines.mergeRoutines([routine(), routine({ routine: "meal_week", enabled: false, last_status: "failed",
      failures: 2, last_error: "Recipes timed out", config: { days: 7 } }),
      routine({ routine: "track_guard", at_time: null, last_status: null, delivery: "inbox" })],
      [{ routine: "morning", enabled: true, last_status: "ok", next_due: "2099-01-01T08:00:00Z" }]);
    const html = htmlOf(routines.RoutinesView, { rows, dryRun: true,
      notice: { routine: "track_guard", status: "ok", preview: "Preview <b>only</b>" },
      onDryRun: noop, onRefresh: noop, onEdit: noop, onRun: noop });
    for (const text of ["Routine", "Morning", "09:00", "notify", "OK", "Meal week", "Paused", "2 failures",
      "Recipes timed out", "Interval", "inbox", "Never", "Dry run", "Preview &lt;b&gt;only&lt;/b&gt;", "Run now", "Edit"])
      ok(html.includes(text), `missing ${text}`);
    const editor = htmlOf(routines.RoutineEditor, { routine: "cycle",
      draft: { ...routines.toRoutineDraft(routine({ routine: "cycle" })), configText: '{"auto_log": true}' },
      fields: { config: "Config bad", at_time: "Time bad" }, notice: "Conflict notice", problem: "Check fields",
      onChange: noop, onSave: noop, onCancel: noop });
    for (const text of ["Edit Cycle", "Enabled", "Time", "Weekday", "Delivery", "Config (JSON)", "auto_log",
      "Config bad", "Time bad", "Conflict notice", "Check fields", "Save routine", "Cancel", "No weekday", "Sunday"])
      ok(editor.includes(text), `editor missing ${text}`);
    assert.match(htmlOf(routines.RoutinesView, { loading: true }), /Loading routines/); assert.match(htmlOf(routines.RoutinesView, { problem: "Down (trace 3)", onRefresh: noop }), /Could not load routines: Down \(trace 3\).*Try again/);
    assert.match(htmlOf(routines.RoutinesView, { rows: [] }), /No routines yet/); assert.match(htmlOf(routines.RoutinesView, { rows, overviewProblem: "Overview down" }), /Next due unavailable: Overview down/);
    const source = read("src/pages/health/routines.tsx");
    for (const marker of ['"/health/routines"', "/health/overview", "healthPath(person,",
      "runRoutineNow(request, routine, dryRun, person)", "preview: result.preview_md", "status === 401", "useLeaveGuard("])
      ok(source.includes(marker), `routines missing ${marker}`);
  });
});

describe("Health connections", () => {
  it("summarises test results and maps account links", () => {
    deep(connections.connectionState(connectionsResult.healthhub), { state: "ok", label: "Connected", tone: "ok", text: "Connected. Subject @ada:test." });
    deep(connections.connectionState(connectionsResult.lifehub_mcp), { state: "failed", label: "Not connected", tone: "bad", text: "Not connected." });
    deep(connections.connectionState(null), { state: "not_tested", label: "Not tested", tone: "muted", text: "" });
    eq(connections.connectionAccountTarget("healthhub").to, "/me/accounts?kind=healthhub");
    eq(connections.connectionAccountTarget("pantry").to, "/me/accounts?kind=pantrynanny");
    eq(connections.connectionAccountTarget("matrix_room").to, "/health/profile");
  });

  it("hides tokens in the webhook list and calls the admin routes", async () => {
    const leaked = connections.sanitizeWebhooks({ webhooks: [{ ...hooked, token: "secret-should-drop", secRet: "x" },
      { name: "cycle-refresh", methods: ["POST"], path: "/hooks/health/cycle-refresh",
        url: "https://b.example/hooks/health/cycle-refresh", configured: false, rotated_at: null, token: "also-secret" }] });
    deep(leaked[0], hooked); eq(JSON.stringify(leaked).includes("secret"), false);
    const calls = [], request = (path, body, method) => { calls.push({ path, body, method });
      if (path.endsWith("/rotate")) return Promise.resolve({ name: "reshuffle", token: "fresh-token-once",
        url: hooked.url, path: hooked.path, rotated_at: "2026-12-22T09:00:00Z" });
      return Promise.resolve({ webhooks: [{ ...hooked, token: "list-secret" }] }); };
    eq(JSON.stringify(await connections.loadWebhooks(request)).includes("list-secret"), false);
    eq((await connections.rotateWebhook(request, "reshuffle")).token, "fresh-token-once");
    deep(calls, [{ path: "/health/webhooks", body: undefined, method: undefined },
      { path: "/health/webhooks/reshuffle/rotate", body: undefined, method: "POST" }]);
    let written = "";
    eq(await connections.copyText("tok", { writeText: async value => { written = value; } }), true); eq(written, "tok");
    eq(await connections.copyText("tok", { writeText: async () => { throw new Error("denied"); } }), false);
    eq(await connections.copyText("tok", null), false);
  });

  it("shows the admin webhook section only for admins and shows a rotated token once", () => {
    const base = { results: connectionsResult, onRefresh: noop, onTest: noop };
    const html = htmlOf(connections.ConnectionsView, base);
    for (const text of ["HealthHub", "Life Hub", "Home Assistant", "PantryNanny", "Recipes", "Calendar", "Weather",
      "Matrix health room", "Required", "read-only", "Connected", "Not connected", "Subject @ada:test.",
      "Test HealthHub", "Manage accounts", "href=\"#/me/accounts?kind=healthhub\"", "Home Assistant settings",
      "href=\"#/settings/home-assistant\""]) ok(html.includes(text), `connections missing ${text}`);
    assert.doesNotMatch(html, /Webhook administration/); assert.doesNotMatch(html, /Rotate token/);
    const adminHtml = htmlOf(connections.ConnectionsView, { ...base, admin: true, webhooks: [hooked],
      rotated: { name: "reshuffle", token: "fresh-token-once", url: hooked.url, path: hooked.path,
        rotated_at: "2026-12-22T09:00:00Z" }, copied: "Copied.", onCopy: noop, onDismissToken: noop, onRotate: noop });
    for (const text of ["Webhook administration", "reshuffle", "PUT, POST", "/hooks/health/reshuffle",
      "https://b.example/hooks/health/reshuffle", "Configured", "Rotate token", "fresh-token-once",
      "shown once and cannot be shown again", "Copy token", "Dismiss token", "Copied.", "21 Dec 2026"])
      ok(adminHtml.includes(text), `admin missing ${text}`);
    const dismissed = htmlOf(connections.ConnectionsView, { ...base, admin: true, webhooks: [hooked] });
    assert.doesNotMatch(dismissed, /fresh-token-once/); assert.match(dismissed, /Webhook administration/);
    assert.match(htmlOf(connections.ConnectionsView, { loading: true }), /Testing connections/); assert.match(htmlOf(connections.ConnectionsView, { problem: "API down (trace 9)" }), /API down \(trace 9\)/);
    const source = read("src/pages/health/connections.tsx");
    for (const marker of ['"/health/connections/test"', '"/health/webhooks"', "/rotate", "if (!admin) return",
      "admin && <WebhookAdminView", "status === 401", "healthPath(person,"])
      ok(source.includes(marker), `connections missing ${marker}`);
    assert.doesNotMatch(source, /localStorage|sessionStorage|console\.(log|debug|info)/);
  });

  it("wires routines and connections into tabs with admin and leaves other placeholders", () => {
    const source = read("src/pages/health/tabs.tsx");
    for (const marker of ['import { HealthRoutinesTab } from "./routines";',
      'import { HealthConnectionsTab } from "./connections";',
      'case "routines": return <HealthRoutinesTab request={request} errors={errors} person={person} />;',
      'case "connections": return <HealthConnectionsTab request={request} errors={errors} person={person} admin={admin} />;',
      "admin={admin}"]) ok(source.includes(marker), `tabs missing ${marker}`);
    assert.match(htmlOf(tabs.HealthPlaceholder, { tab: tabs.HEALTH_TABS[2] }), /Principles is not built yet/); assert.match(source, /HealthPlaceholder tab=/);
  });
});

describe("Health memory", () => {
  it("parses the memory response, loads per person, deletes and forwards 401", async () => {
    const raw = { memories: [{ key: "diet", value: "Prefers fish", category: "diet", importance: 2,
      updated_at: "2026-12-20T09:00:00Z" }, { key: "", value: "skip" }, null],
      note: { summary: "Weekly note", through_turn_id: 7, updated_at: "2026-12-20T10:00:00Z" } };
    const items = memory.memoryItems(raw);
    eq(items.length, 1); deep([items[0].category, items[0].importance], ["diet", 2]);
    eq(memory.chatNoteOf(raw).through_turn_id, 7); eq(memory.chatNoteOf({ note: null }), null);
    eq(memory.memoryItems({ memories: [{ key: "x", value: 5 }] })[0].category, "other");
    const calls = [], errors = [];
    const res = await memory.loadMemoryTabData(async path => { calls.push(path); return raw; }, "mila", e => errors.push(e));
    eq(res.memories.length, 1); eq(res.note.summary, "Weekly note"); eq(res.problem, "");
    deep(calls, ["/health/memory?person=mila"]);
    const failed = await memory.loadMemoryTabData(async () => { throw new api.APIError(401, "Sign in to continue"); }, "", e => errors.push(e));
    eq(failed.memories.length, 0); assert.match(failed.problem, /Sign in to continue/); eq(errors[0].status, 401);
    const del = [];
    await memory.deleteMemory(async (path, body, method) => { del.push({ path, body, method }); return { forgotten: "a/b" }; }, "a/b", "mila");
    deep(del, [{ path: "/health/memory/a%2Fb?person=mila", body: undefined, method: "DELETE" }]);
  });

  it("renders the running note, memory rows, delete and states safely", () => {
    const html = htmlOf(memory.MemoryView, { loaded: true, onRefresh: noop, onDelete: noop,
      note: { summary: "Weekly <note>", through_turn_id: 7, updated_at: "2026-12-20T10:00:00Z" },
      memories: [{ key: "diet", value: "Eats <b>fish</b>", category: "diet", importance: 2, updated_at: "2026-12-20T09:00:00Z" }] });
    for (const text of ["Running note", "Weekly &lt;note&gt;", "Through turn #7", "20 Dec 2026", "Memories",
      "diet", "Eats &lt;b&gt;fish&lt;/b&gt;", "Importance", "Delete", "Recent turns are in Activity"])
      ok(html.includes(text), `memory missing ${text}`);
    assert.doesNotMatch(html, /<b>fish<\/b>/); assert.doesNotMatch(html, /<note>/);
    assert.match(htmlOf(memory.MemoryView, { loaded: true, memories: [], note: null }), /No memories yet/);
    assert.match(htmlOf(memory.MemoryView, { loading: true }), /Loading memories/);
    assert.match(htmlOf(memory.MemoryView, { problem: "Down (trace 4)", onRefresh: noop }),
      /Could not load memory: Down \(trace 4\).*Try again/);
    const source = read("src/pages/health/memory.tsx");
    for (const marker of ['"/health/memory"', "DELETE", "status === 404", "status === 401", "ConfirmButton",
      "healthPath(person,", "onConfirm={() => onDelete?.(row.key)}"]) ok(source.includes(marker), `memory missing ${marker}`);
  });
});

describe("Health activity", () => {
  const runEntry = (over = {}) => ({ kind: "routine_run", at: "2026-12-21T06:00:00Z", routine: "morning",
    run: { id: 1, routine_id: 1, slot: "2026-12-21", status: "ok", reason: null, trace_id: 42,
      message_md: null, started_at: "2026-12-21T06:00:00Z", finished_at: "2026-12-21T06:01:00Z", ...over } });
  const chatEntry = (over = {}) => ({ kind: "chat_turn", at: "2026-12-21T09:00:00Z",
    turn: { id: 9, sent_at: "2026-12-21T09:00:00Z", user_text: "Hi <script>", reply_text: "Logged <b>oats</b>",
      writes: ["health.day_log: breakfast", "health.thought: note"], ...over } });

  it("builds scoped paths, dedupes appended pages, parses writes and forwards 401", async () => {
    eq(activity.activityPath("mila", "c1"), "/health/activity?limit=20&cursor=c1&person=mila");
    eq(activity.activityPath(null, null), "/health/activity?limit=20");
    const first = runEntry(), second = chatEntry();
    deep(activity.appendActivityEntries([first], [first, second]).map(activity.entryKey),
      [activity.entryKey(first), activity.entryKey(second)]);
    deep(activity.writesLines("a\n b"), ["a", "b"]); deep(activity.writesLines(["a", null, " "]), ["a"]);
    eq(activity.sanitizeActivityEntries({ entries: [first, {}, { kind: "chat_turn" }, null] }).length, 1);
    const calls = [], errors = [];
    const page = await activity.loadActivityPage(async path => { calls.push(path); return { entries: [first, second], next_cursor: "c1" }; },
      null, "mila", e => errors.push(e));
    eq(page.entries.length, 2); eq(page.nextCursor, "c1");
    const page2 = await activity.loadActivityPage(async path => { calls.push(path); return { entries: [second], next_cursor: "c1" }; }, "c1", "mila");
    eq(page2.entries.length, 1); eq(page2.nextCursor, null);
    deep(calls, ["/health/activity?limit=20&person=mila", "/health/activity?limit=20&cursor=c1&person=mila"]);
    const failed = await activity.loadActivityPage(async () => { throw new api.APIError(401, "Sign in to continue"); }, null, "", e => errors.push(e));
    assert.match(failed.problem, /Sign in to continue/); eq(errors[0].status, 401);
  });

  it("renders routine runs and chat turns safely, links admin traces and handles states", () => {
    const entries = [runEntry({ status: "failed", reason: "Recipes timed out", trace_id: 42,
      message_md: "Preview <img src=x onerror=alert(1)>" }), chatEntry()];
    const adminHtml = htmlOf(activity.ActivityView, { entries, admin: true, nextCursor: "c1",
      onRefresh: noop, onLoadMore: noop });
    for (const text of ["Routine run", "Failed", "Morning", "slot 2026-12-21", "21 Dec 2026", "Trace #42",
      "href=\"#/monitor/turns/42\"", "Error: Recipes timed out", "Preview &lt;img src=x onerror=alert(1)&gt;",
      "Chat turn", "You:", "Hale:", "Logged &lt;b&gt;oats&lt;/b&gt;", "health.day_log: breakfast", "Load more"])
      ok(adminHtml.includes(text), `activity missing ${text}`);
    assert.doesNotMatch(adminHtml, /<img /); assert.doesNotMatch(adminHtml, /<script>/);
    const nonAdmin = htmlOf(activity.ActivityView, { entries, admin: false });
    assert.match(nonAdmin, /Trace #42/); assert.doesNotMatch(nonAdmin, /href="#\/monitor\/turns\/42"/);
    assert.match(nonAdmin, /End of activity/);
    assert.match(htmlOf(activity.ActivityView, { loading: true }), /Loading activity/);
    assert.match(htmlOf(activity.ActivityView, { problem: "Down (trace 5)", onRefresh: noop }),
      /Could not load activity: Down \(trace 5\).*Try again/);
    assert.match(htmlOf(activity.ActivityView, { entries: [] }), /No activity yet/);
    const source = read("src/pages/health/activity.tsx");
    for (const marker of ["/health/activity?", "appendActivityEntries(rows, result.entries)", "seenCursors",
      "status === 401", "healthPath(person,", "pathFor(\"monitor.turn\"", "Load more"])
      ok(source.includes(marker), `activity missing ${marker}`);
    assert.doesNotMatch(source, /dangerouslySetInnerHTML/);
  });

  it("wires Memory and Activity into tabs with admin and leaves HB-34 placeholders", () => {
    const source = read("src/pages/health/tabs.tsx");
    for (const marker of ['import { HealthMemoryTab } from "./memory";',
      'import { HealthActivityTab } from "./activity";',
      'case "memory": return <HealthMemoryTab request={request} errors={errors} person={person} />;',
      'case "activity": return <HealthActivityTab request={request} errors={errors} person={person} admin={admin} />;'])
      ok(source.includes(marker), `tabs missing ${marker}`);
    assert.match(htmlOf(tabs.HealthPlaceholder, { tab: tabs.HEALTH_TABS[3] }), /My data is not built yet/);
  });
});
