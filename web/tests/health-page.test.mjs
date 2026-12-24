// HB-33a: Health routes, tab shell, Overview and the Hale chat panel. JSX modules load through
// Vite's SSR loader (the console page-test idiom); every fixture is synthetic and no network runs.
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
const eq = assert.equal, deep = assert.deepEqual, ok = assert.ok;
const noop = () => undefined;
let server, router, pages, tabs, overview, healthChat, stream, healthProfile, api;

before(async () => {
  server = await createServer({ root, configFile: false, logLevel: "error", appType: "custom",
    server: { middlewareMode: true, ws: false }, optimizeDeps: { noDiscovery: true, include: [] } });
  router = await server.ssrLoadModule("/src/lib/router.tsx");
  pages = await server.ssrLoadModule("/src/shell/pages.tsx");
  tabs = await server.ssrLoadModule("/src/pages/health/tabs.tsx");
  overview = await server.ssrLoadModule("/src/pages/health/overview.tsx");
  healthChat = await server.ssrLoadModule("/src/pages/health/chat.tsx");
  stream = await server.ssrLoadModule("/src/chat/stream.ts");
  healthProfile = await server.ssrLoadModule("/src/pages/health/profile.tsx");
  api = await server.ssrLoadModule("/src/lib/api.ts");
  DRAFT_BASE = healthProfile.toProfileDraft(profileView());
});
after(async () => { await server?.close(); });

const CONNECTIONS = { healthhub: true, lifehub_mcp: false, home_assistant: true, pantry: false,
  recipes: false, calendar: true, weather: true, matrix_room: false };
const profile = { person_key: "ada", enabled: true, healthhub_account_id: 1, lifehub_account_id: null,
  healthhub_subject: "@ada:test", partner_person_key: null, matrix_room: null, coach_tone: "balanced",
  reply_length: "normal", share_with_partner: false, quiet_start: "22:00:00", quiet_end: "07:00:00",
  notes: "Be practical", version: 3, created_at: null, updated_at: "2026-12-20T10:00:00Z" };
const goal = { id: 1, person_key: "ada", metric: "weight_kg", title: "Reach 60", start_value: 70,
  target_value: 60, start_on: "2026-01-01", target_on: "2026-03-01", status: "active", version: 1,
  current_value: 67.5, progress_pct: 25, created_at: null, updated_at: null };
const overviewData = (over = {}) => ({
  profile, connection: CONNECTIONS,
  today: { weight: 67.5, kcal_in: 255, kcal_target: 1900, protein: 9, steps: 0, sleep_score: null },
  track_guard: [
    { id: "logging_gap", severity: 1, evidence: { days: 2 } },
    { id: "bp_raised", severity: 3, evidence: { systolic: 142, observed_on: "2026-12-20", note: "rested" } },
  ],
  routines: [
    { routine: "morning", enabled: true, last_status: "ok", next_due: "2099-01-01T08:00:00Z" },
    { routine: "meal_week", enabled: false, last_status: "failed" },
  ],
  goals: [goal], ...over,
});

describe("health routes, navigation and shell", () => {
  it("registers /health and /health/:tab as non-admin Me/Health routes mounted by main", () => {
    const spec = router.route("health.overview"), tab = router.route("health.tab");
    eq(spec.path, "/health"); eq(spec.area, "me"); eq(spec.group, "Me"); eq(spec.section, "Health");
    eq(spec.label, "Health"); eq(spec.title, "Health"); eq(spec.admin, undefined);
    eq(tab.path, "/health/:tab"); eq(tab.hidden, true); eq(tab.search, false); eq(tab.admin, undefined);
    eq(router.matchRoute("/health")?.route.id, "health.overview");
    deep(router.matchRoute("/health/activity")?.params, { tab: "activity" });
    eq(router.resolvePath("/health/profile").redirect, false);
    const main = read("src/main.tsx");
    ok(main.includes('import { HealthPage } from "./pages/health/tabs";'));
    ok(/case "health\.overview":\s*case "health\.tab": return <HealthPage request=\{api\} errors=\{errors\} admin=\{user\.role === "admin"\} \/>/.test(main));
  });

  it("unfolds Health in the sidebar for every session and lights it on its tabs", () => {
    eq(pages.buildNav().primary.map(leaf => leaf.id).at(-1), "health.overview");
    deep(pages.buildNav({ admin: false }).primary.map(leaf => leaf.id), ["health.overview"]);
    eq(pages.activeLeafId(router.route("health.tab"), { tab: "profile" }), "health.overview");
    eq(pages.activeLeafId(router.route("health.overview"), {}), "health.overview");
    eq(pages.navBranchFor(router.route("health.overview")), undefined);
    eq(pages.inSidebar(router.route("health.overview")), true);
    eq(pages.inPalette(router.route("health.overview")), true);
    eq(pages.inPalette(router.route("health.tab")), false);
  });

  it("lists the nine tabs with route links and falls back to Overview on an unknown tab", () => {
    deep(tabs.HEALTH_TABS.map(item => item.id), ["overview", "profile", "principles", "data",
      "routines", "connections", "memory", "activity", "journal"]);
    eq(tabs.healthTabPath("overview"), "/health");
    eq(tabs.healthTabPath("profile"), "/health/profile");
    eq(tabs.healthTabFromRoute("health.overview", undefined), "overview");
    eq(tabs.healthTabFromRoute("health.tab", "activity"), "activity");
    eq(tabs.healthTabFromRoute("health.tab", "bogus"), "overview");
    const html = renderToStaticMarkup(createElement(tabs.HealthPlaceholder, { tab: tabs.HEALTH_TABS[2] }));
    assert.match(html, /Principles is not built yet/);
    const page = renderToStaticMarkup(createElement(tabs.HealthPage, { request: noop, errors: noop }));
    assert.match(page, /<h1>Health<\/h1>/);
    assert.match(page, /aria-label="Health sections"/);
    assert.match(page, /href="#\/health"[^>]*>Overview</);
    assert.match(page, /href="#\/health\/profile"[^>]*>Profile &amp; targets</);
    assert.match(page, /id="health-chat-panel"/);
    assert.ok(page.indexOf('id="health-chat-panel"') < page.indexOf('id="health-tab-content"'), "chat sits above the tab content");
    assert.match(page, /Chat with Hale/);
    assert.doesNotMatch(page, /Viewing person/);
    const adminPage = renderToStaticMarkup(createElement(tabs.HealthPage, { request: noop, errors: noop, admin: true }));
    assert.match(adminPage, /aria-label="Viewing person"/);
    assert.match(adminPage, /<option value=""[^>]*>Select a person…<\/option>/);
    const picker = renderToStaticMarkup(createElement(tabs.HealthPersonPicker, { people: [{ key: "mila", display_name: "Mila" }], person: "mila", onChange: noop }));
    assert.match(picker, /<select aria-label="Viewing person">/);
    assert.match(picker, /<option value="mila" selected="">Mila<\/option>/);
    assert.match(tabs.healthTabItems("mila").find(item => item.id === "overview").to, /^\/health\?person=mila$/);
    assert.match(read("src/pages/health/tabs.tsx"), /endpoint=\{healthPath\(person, HEALTH_CHAT_ENDPOINT\)\}/);
    assert.match(read("src/pages/health/chat.tsx"), /endpoint,/);
  });
});

describe("health overview", () => {
  const render = props => renderToStaticMarkup(createElement(overview.OverviewView, {
    data: overviewData(), messages: [], dryRun: false, onRefresh: noop, onRun: noop, ...props,
  }));

  it("shows today's numbers with Not measured, real zero and the protein floor", () => {
    const html = render({ proteinFloor: 100 });
    assert.match(html, /67[.,]5 kg/);
    assert.match(html, /255 kcal/);
    assert.match(html, /1[.,]900 kcal/);
    assert.match(html, /9 g/);
    assert.match(html, /100 g floor/);
    assert.match(html, /0 steps/);
    assert.match(html, /Not measured/);
    eq((html.match(/Not measured/g) ?? []).length, 1, "only sleep_score is unmeasured");
    const allNull = render({ data: overviewData({ today: { weight: null, kcal_in: null, kcal_target: null,
      protein: null, steps: null, sleep_score: null } }) });
    assert.doesNotMatch(allNull, /0 steps/);
    eq((allNull.match(/Not measured/g) ?? []).length >= 5, true);
  });

  it("sorts findings by severity and opens evidence details", () => {
    const html = render();
    ok(html.indexOf("Raised blood pressure (High)") < html.indexOf("Logging gap (Low)"));
    assert.match(html, /<details>/);
    assert.match(html, /Systolic/);
    assert.match(html, /142 mmHg/);
    assert.match(html, /20 Dec 2026/);
    assert.match(render({ data: overviewData({ track_guard: [] }) }), /No Track guard findings right now\./);
  });

  it("shows goal progress, routine status/next due and the profile/connection summary", () => {
    const html = render();
    assert.match(html, /Reach 60/);
    assert.match(html, /25%/);
    assert.match(html, /In progress/);
    assert.match(html, /Morning/);
    assert.match(html, /OK/);
    assert.match(html, /Not scheduled/);
    assert.match(html, /Meal week/);
    assert.match(html, /HealthHub <span class="badge ok">Connected<\/span>/);
    assert.match(html, /Life Hub <span class="badge muted">Not connected<\/span>/);
    assert.match(html, /href="#\/health\/profile"/);
    assert.match(html, /href="#\/me\/accounts"/);
    assert.match(html, /Run now/);
    assert.match(html, /Dry run/);
    const empty = render({ data: overviewData({ goals: [], routines: [], connection: { ...CONNECTIONS, healthhub: false } }) });
    assert.match(empty, /No goals yet\./);
    assert.match(empty, /No routines yet\./);
    assert.match(empty, /Connect it under Connected accounts/);
  });

  it("shows the last five Hale messages, run preview/errors, and loading/error/empty states", () => {
    const entries = Array.from({ length: 6 }, (_, index) => ({
      kind: "chat_turn", at: `2026-12-2${index}T09:00:00Z`,
      turn: { id: index + 1, sent_at: `2026-12-2${index}T09:00:00Z`, user_text: `Question ${index}`,
        reply_text: `Reply ${index}` },
    }));
    entries.splice(2, 0, { kind: "routine_run", at: "2026-12-21T06:00:00Z",
      routine: "morning", run: { id: 9, routine_id: 1, slot: "2026-12-21", status: "ok" } });
    deep(overview.recentChatTurns(entries).map(turn => turn.id), [1, 2, 3, 4, 5]);
    const html = render({ messages: overview.recentChatTurns(entries), runNotice: { routine: "track_guard", status: "ok",
      preview: "Preview only: no log written." }, runProblem: "" });
    assert.match(html, /Question 0/);
    assert.match(html, /Reply 4/);
    assert.match(html, /Ran Track guard: OK/);
    assert.match(html, /Preview only: no log written\./);
    assert.match(render({ data: overviewData({ goals: [], routines: [], track_guard: [] }) }), /No Hale messages yet/);
    assert.match(render({ data: null, loading: true }), /Loading health overview/);
    assert.match(render({ data: null, problem: "Down (trace 12)" }), /Could not load your health overview: Down \(trace 12\).*Try again/);
    assert.match(render({ data: null, loading: false }), /No health data yet/);
  });

  it("fetches overview/profile/activity and posts routine runs with the dry-run flag", async () => {
    const calls = [];
    const request = (path, body, method) => {
      calls.push({ path, body, method });
      return Promise.resolve({ run_id: null, status: "ok", preview_md: "draft" });
    };
    const result = await overview.runRoutineNow(request, "track_guard", true);
    eq(result.preview_md, "draft");
    deep(calls, [{ path: "/health/routines/track_guard/run", body: { dry_run: true }, method: "POST" }]);
    const source = read("src/pages/health/overview.tsx");
    for (const marker of ['"/health/overview"', '"/health/profile"', "/health/activity${cursor",
      "formatToday(data.today", "sortFindings(data.track_guard)", "goalProgress(goal", "nextDueView(",
      "recentChatTurns(", "runRoutineNow("]) ok(source.includes(marker), `overview missing ${marker}`);
  });

  it("follows activity cursors past routine runs, keeps chat turns newest first and stops safely", async () => {
    const run = index => ({ kind: "routine_run", at: "2026-12-21T06:00:00Z", routine: "morning",
      run: { id: index, routine_id: 1, slot: "2026-12-21", status: "ok" } });
    const chat = id => ({ kind: "chat_turn", at: "2026-12-21T09:00:00Z", turn: { id, sent_at: "2026-12-21T09:00:00Z",
      user_text: `Q${id}`, reply_text: `A${id}` } });
    const pages = {
      "": { entries: [...Array.from({ length: 20 }, (_, i) => run(i)), chat(9)], next_cursor: "c1" },
      "?cursor=c1": { entries: [...Array.from({ length: 20 }, (_, i) => run(20 + i)), chat(8)], next_cursor: "c2" },
      "?cursor=c2": { entries: [run(40), chat(7)], next_cursor: null },
    };
    const calls = [];
    const turns = await overview.loadRecentChatTurns(async path => { calls.push(path);
      const key = path.includes("cursor=c1") ? "?cursor=c1" : path.includes("cursor=c2") ? "?cursor=c2" : "";
      return pages[key] ?? { entries: [], next_cursor: null };
    }, "mila");
    deep(turns.map(turn => turn.id), [9, 8, 7]);
    deep(calls, ["/health/activity?person=mila", "/health/activity?cursor=c1&person=mila",
      "/health/activity?cursor=c2&person=mila"]);
    eq(overview.healthPath("mila", "/health/activity?cursor=c1"), "/health/activity?cursor=c1&person=mila");
    eq(overview.healthPath(null, "/health/overview"), "/health/overview");
    const repeats = [];
    const repeated = await overview.loadRecentChatTurns(async path => { repeats.push(path);
      return { entries: [], next_cursor: "same" }; });
    deep(repeated, []); eq(repeats.length, 2);
    const malformed = [];
    await overview.loadRecentChatTurns(async path => { malformed.push(path); return { entries: [], next_cursor: 42 }; });
    eq(malformed.length, 1);
    let bounded = 0;
    await overview.loadRecentChatTurns(async () => { bounded++; return { entries: [], next_cursor: `c${bounded}` }; });
    eq(bounded, overview.ACTIVITY_PAGE_CAP);
  });

  it("loads overview/profile/activity with mocked fetches, forwards 401 and clears failed activity", async () => {
    const seen = [];
    const okLoad = await overview.loadOverviewTabData(async path => { seen.push(path);
      if (path.includes("/health/profile")) return { healthhub: { protein_floor_g: 100 } };
      if (path.includes("/health/activity")) return { entries: [{ kind: "chat_turn", turn: { id: 1, reply_text: "Hi" } }], next_cursor: null };
      return overviewData();
    }, "mila");
    eq(okLoad.overview.profile.person_key, "ada"); eq(okLoad.proteinFloor, 100);
    eq(okLoad.messages[0].reply_text, "Hi"); eq(okLoad.problem, ""); eq(okLoad.messagesProblem, "");
    deep(seen.sort(), ["/health/activity?person=mila", "/health/overview?person=mila", "/health/profile?person=mila"]);
    const errors = [];
    const failed = await overview.loadOverviewTabData(async path => {
      if (path.includes("/health/activity")) throw new api.APIError(401, "Sign in to continue");
      if (path.includes("/health/profile")) throw new api.APIError(500, "Profile down");
      throw new api.APIError(500, "Overview down");
    }, "", error => errors.push(error));
    eq(failed.overview, undefined); assert.match(failed.problem, /Overview down/);
    deep(failed.messages, []); assert.match(failed.messagesProblem, /Sign in to continue/);
    eq(errors.length, 1); eq(errors[0].status, 401);
    const calls = [];
    await overview.runRoutineNow(async (...args) => { calls.push(args); return { status: "ok" }; }, "morning", true, "mila");
    deep(calls, [["/health/routines/morning/run?person=mila", { dry_run: true }, "POST"]]);
  });
});

describe("Hale chat panel", () => {
  it("enforces the endpoint's text and image rules and builds image-only text", () => {
    const image = "data:image/png;base64,AAAA";
    eq(healthChat.healthChatPromptProblem("  hi  ", []), "");
    eq(healthChat.healthChatPromptProblem("", []), "Write a message or attach a picture.");
    eq(healthChat.healthChatPromptProblem("", [image]), "");
    eq(healthChat.healthChatPromptProblem("x".repeat(4001), []), "Messages can be up to 4,000 characters.");
    eq(healthChat.healthChatPromptProblem("x".repeat(4000), []), "");
    eq(healthChat.healthChatPromptProblem("hi", Array(5).fill(image)), "Up to 4 pictures a message.");
    eq(healthChat.healthChatPromptProblem("hi", ["https://example.test/a.png"]), "Each picture must be an image data URL.");
    eq(healthChat.healthChatText("", [image]), "What is in this picture?");
    eq(healthChat.healthChatText("  log this ", []), "log this");
  });

  it("renders the panel with health suggestions, picture attach/remove and the chat endpoint", () => {
    const html = renderToStaticMarkup(createElement(healthChat.HealthChatPanel, { errors: noop }));
    assert.match(html, /Chat with Hale/);
    assert.match(html, /Log breakfast: oats and coffee/);
    assert.match(html, /Message Hale/);
    assert.match(html, /Add picture/);
    assert.match(html, />Send</);
    const source = read("src/pages/health/chat.tsx");
    for (const marker of ['HEALTH_CHAT_ENDPOINT = "/health/chat"', "useChat(", "ChatThread",
      "Composer", "onPictures={setPictures}", "healthChatPromptProblem", "healthChatText", "status === 401",
      "if (!(await chat.send("]) ok(source.includes(marker), `chat missing ${marker}`);
  });

  it("parses health SSE delta/progress/done events, errors and HTTP failures", async () => {
    const realFetch = globalThis.fetch;
    let captured;
    const encoder = new TextEncoder();
    const sse = text => new Response(new ReadableStream({ start(controller) {
      controller.enqueue(encoder.encode(text)); controller.close();
    } }), { status: 200, headers: { "Content-Type": "text/event-stream" } });
    try {
      globalThis.fetch = async (url, init) => {
        captured = { url, init };
        return sse('event: delta\ndata: {"text":"Reading your log","phase":"progress"}\n\n'
          + 'event: delta\ndata: {"text":"Logged breakfast."}\n\n'
          + 'event: done\ndata: {"trace_id":7,"silent":false}\n\n');
      };
      const events = [];
      for await (const event of stream.chatStream("/health/chat", { text: "hi",
        images: ["data:image/png;base64,AAAA"] })) events.push(event);
      eq(captured.url, "/admin/api/health/chat");
      eq(captured.init.method, "POST");
      eq(captured.init.headers.Accept, "text/event-stream");
      deep(JSON.parse(captured.init.body), { text: "hi", images: ["data:image/png;base64,AAAA"] });
      deep(events, [
        { kind: "delta", data: { text: "Reading your log", phase: "progress" } },
        { kind: "delta", data: { text: "Logged breakfast." } },
        { kind: "done", data: { trace_id: 7, silent: false } },
      ]);

      globalThis.fetch = async () => sse('event: error\ndata: {"message":"Hale could not answer just now."}\n\n');
      const failed = [];
      for await (const event of stream.chatStream("/health/chat", { text: "hi" })) failed.push(event);
      deep(failed, [{ kind: "error", data: { message: "Hale could not answer just now." } }]);

      globalThis.fetch = async () => new Response(JSON.stringify({ detail: "The chat message is not valid." }),
        { status: 422, headers: { "Content-Type": "application/json" } });
      await assert.rejects(async () => {
        for await (const _ of stream.chatStream("/health/chat", { text: "" })) { /* none */ }
      }, error => error.status === 422 && error.message === "The chat message is not valid.");
      assert.match(read("src/chat/use-chat.ts"), /phase === "progress"/);
    } finally {
      globalThis.fetch = realFetch;
    }
  });
});

const hhProfile = {
  sex: "female", birthdate: "1990-06-15", height_cm: 168, start_weight_kg: 80, activity_level: "moderate",
  kcal_target: 1800, protein_floor_g: 110, goal_weight_kg: 65, target_rate_kg_wk: 0.5,
  coach_tone: "balanced", reply_length: "normal", want_morning_brief: true, want_evening_review: false,
  show_day_macros: true, show_left_to_plan: false, show_movement: true,
};
const profileView = (hh = hhProfile, over = {}) => ({ ...profile, healthhub: hh, ...over });
let DRAFT_BASE;
const TODAY = new Date("2026-12-21T12:00:00Z");

describe("Health profile: split fields, validation, conflicts and save", () => {
  it("maps the merged view into one draft and sends only changed fields", () => {
    const live = healthProfile.toProfileDraft(profileView({ ...hhProfile, coach_tone: "gentle", reply_length: "short" },
      { coach_tone: "direct", reply_length: "detailed" }));
    deep([live.coach_tone, live.reply_length], ["gentle", "short"]);
    const quiet = healthProfile.clearProfileFieldErrors({ quiet: "overlap", quiet_start: "overlap",
      quiet_end: "overlap", notes: "bad" }, { quiet_end: "23:00" });
    deep([quiet.quiet, quiet.quiet_end, quiet.quiet_start, quiet.notes], [undefined, undefined, "overlap", "bad"]);
    const draft = healthProfile.toProfileDraft(profileView({ ...hhProfile, want_evening_review: true,
      kcal_target: 1750, goal_weight_kg: 64, target_rate_kg_wk: 0.4 }));
    deep([draft.partner_person_key, draft.matrix_room, draft.quiet_start, draft.quiet_end], ["", "", "22:00", "07:00"]);
    deep([draft.want_morning_brief, draft.want_evening_review, draft.kcal_target, draft.protein_floor_g],
      [true, true, 1750, 110]);
    deep([draft.goal_weight_kg, draft.target_rate_kg_wk, draft.version], [64, 0.4, 3]);
    const disconnected = healthProfile.toProfileDraft(profileView(null));
    deep([disconnected.kcal_target, disconnected.want_morning_brief, disconnected.target_rate_kg_wk], [null, null, null]);
    eq(healthProfile.profileDirty(DRAFT_BASE, DRAFT_BASE), false);
    const next = { ...DRAFT_BASE, partner_person_key: "  mila  ", quiet_start: "", notes: "Gentle",
      kcal_target: 1700, want_evening_review: true, target_rate_kg_wk: 0 };
    eq(healthProfile.profileDirty(DRAFT_BASE, next), true);
    deep(healthProfile.profilePatch(DRAFT_BASE, next), { version: 3, partner_person_key: "mila", quiet_start: null,
      notes: "Gentle", want_evening_review: true, kcal_target: 1700, target_rate_kg_wk: 0 });
    deep(healthProfile.profilePatch(DRAFT_BASE, DRAFT_BASE), { version: 3 });
  });

  it("reloads the latest row on conflict while keeping the user's edits", () => {
    const draft = { ...DRAFT_BASE, notes: "Mine", kcal_target: 1700 };
    const latest = profileView({ ...hhProfile, kcal_target: 1900, goal_weight_kg: 64 },
      { notes: "Theirs", version: 5, quiet_start: "21:30:00" });
    const merged = healthProfile.mergeProfileConflict(DRAFT_BASE, draft, latest);
    deep([merged.draft.notes, merged.draft.kcal_target, merged.draft.goal_weight_kg, merged.draft.quiet_start],
      ["Mine", 1700, 64, "21:30"]);
    deep([merged.draft.version, merged.baseline.version, merged.baseline.notes], [5, 5, "Theirs"]);
    eq(healthProfile.profileDirty(merged.baseline, merged.draft), true);
  });

  it("checks the 07 §7.1 kcal floor and gain-rate sign before saving", () => {
    eq(healthProfile.safeKcalFloor(hhProfile, TODAY), 1660);
    eq(healthProfile.safeKcalFloor({ ...hhProfile, sex: "male" }, TODAY), 1843);
    eq(healthProfile.safeKcalFloor({ ...hhProfile, sex: "woman", height_cm: 150, start_weight_kg: 50,
      birthdate: "1980-01-01" }, TODAY), 1300);
    eq(healthProfile.safeKcalFloor({ ...hhProfile, sex: "man", height_cm: 150, start_weight_kg: 50,
      birthdate: "1980-01-01" }, TODAY), 1500);
    eq(healthProfile.safeKcalFloor({ ...hhProfile, birthdate: "1990-12-22" }, TODAY), 1666);
    eq(healthProfile.safeKcalFloor(null, TODAY), null);
    eq(healthProfile.safeKcalFloor({ ...hhProfile, sex: "other" }, TODAY), null);
    eq(healthProfile.safeKcalFloor({ ...hhProfile, height_cm: null }, TODAY), null);
    const opts = { baseline: DRAFT_BASE, now: TODAY, gainGoalActive: false };
    const low = healthProfile.validateProfileDraft({ ...DRAFT_BASE, kcal_target: 1600 }, hhProfile, opts);
    assert.match(low.kcal_target, /below the safe floor of 1660 kcal\/day.*BMR x 1\.1.*1500.*1300/);
    deep(healthProfile.validateProfileDraft({ ...DRAFT_BASE, kcal_target: 1660 }, hhProfile, opts), {});
    assert.match(healthProfile.validateProfileDraft({ ...DRAFT_BASE, kcal_target: 0 }, hhProfile, opts).kcal_target, /positive/);
    assert.match(healthProfile.validateProfileDraft({ ...DRAFT_BASE, protein_floor_g: -1 }, hhProfile, opts).protein_floor_g, /negative/);
    assert.match(healthProfile.validateProfileDraft({ ...DRAFT_BASE, goal_weight_kg: 10 }, hhProfile, opts).goal_weight_kg, /25 and 300/);
    assert.match(healthProfile.validateProfileDraft({ ...DRAFT_BASE, target_rate_kg_wk: -0.5 }, hhProfile, opts).target_rate_kg_wk,
      /active weight-gain goal/);
    deep(healthProfile.validateProfileDraft({ ...DRAFT_BASE, target_rate_kg_wk: -0.25 }, hhProfile,
      { ...opts, gainGoalActive: true }), {});
    // Unchanged invalid stored values do not block editing another field.
    const old = { ...DRAFT_BASE, kcal_target: 1000 };
    deep(healthProfile.validateProfileDraft({ ...old, notes: "Changed" }, hhProfile, { ...opts, baseline: old }), {});
    const gain = { id: 2, metric: "weight_kg", start_value: 60, target_value: 70, status: "active" };
    eq(healthProfile.hasActiveGainGoal([gain]), true);
    eq(healthProfile.hasActiveGainGoal([{ ...gain, status: "dropped" }]), false);
    eq(healthProfile.hasActiveGainGoal([{ ...gain, metric: "steps_avg" }]), false);
    eq(healthProfile.hasActiveGainGoal(null), false);
  });

  it("maps 422 errors to their inline fields and carries the trace id", () => {
    const map = message => healthProfile.mapProfileProblem(new api.APIError(422, message));
    deep(Object.keys(map("kcal_target 900 is below the safe floor").fields), ["kcal_target"]);
    deep(Object.keys(map("protein_floor_g cannot be negative").fields), ["protein_floor_g"]);
    deep(Object.keys(map("A negative target_rate_kg_wk is refused").fields), ["target_rate_kg_wk"]);
    deep(Object.keys(map("goal_weight_kg must be 25-300").fields), ["goal_weight_kg"]);
    deep(Object.keys(map("Choose an existing partner_person_key").fields), ["partner_person_key"]);
    deep(Object.keys(map("matrix_room is too long").fields), ["matrix_room"]);
    deep(Object.keys(map("quiet_end must follow quiet_start").fields).sort(), ["quiet", "quiet_end", "quiet_start"]);
    deep(Object.keys(map("notes are too long").fields), ["notes"]);
    deep(map("Something else").fields, {});
    eq(healthProfile.profileErrorText(new api.APIError(500, "Boom", 42)), "Boom (trace 42)");
    assert.match(healthProfile.profileErrorText(new api.APIError(409, "This row changed since you loaded it")),
      /Changed elsewhere/);
  });

  it("saves only the patch, keeps the HealthHub view and handles conflict, 422 and no-op", async () => {
    const calls = [];
    const request = (path, body, method) => {
      calls.push({ path, body, method });
      return Promise.resolve({ ...profileView(null), notes: "Mine", version: 4, healthhub: null });
    };
    const draft = { ...DRAFT_BASE, notes: "Mine" };
    const saved = await healthProfile.saveProfileDraft({ request, view: profileView(), baseline: DRAFT_BASE, draft });
    ok(saved.ok);
    deep(calls, [{ path: "/health/profile", body: { version: 3, notes: "Mine" }, method: "PUT" }]);
    deep([saved.status, saved.draft.notes, saved.draft.version, saved.view.healthhub?.sex], ["Saved.", "Mine", 4, "female"]);

    const none = [];
    const noop = await healthProfile.saveProfileDraft({ request: (...args) => { none.push(args); return Promise.resolve({}); },
      view: profileView(), baseline: DRAFT_BASE, draft: DRAFT_BASE });
    ok(noop.ok); eq(noop.status, "No changes to save."); deep(none, []);

    const blocked = await healthProfile.saveProfileDraft({ request: (...args) => { none.push(args); return Promise.resolve({}); },
      view: profileView(), baseline: DRAFT_BASE, draft: { ...DRAFT_BASE, kcal_target: 1200 }, now: TODAY });
    ok(!blocked.ok); ok(blocked.fields.kcal_target); assert.match(blocked.message, /highlighted fields/); deep(none, []);

    const conflictCalls = [];
    const latest = profileView({ ...hhProfile, kcal_target: 1900, goal_weight_kg: 64 },
      { notes: "Theirs", version: 5 });
    const conflict = await healthProfile.saveProfileDraft({
      request: (path, body, method) => {
        conflictCalls.push({ path, body, method });
        if (method === "PUT") return Promise.reject(new api.APIError(409, "This row changed since you loaded it"));
        return Promise.resolve(latest);
      },
      view: profileView(), baseline: DRAFT_BASE, draft: { ...DRAFT_BASE, notes: "Mine", kcal_target: 1700 }, now: TODAY,
    });
    ok(!conflict.ok); eq(conflict.conflict, true);
    assert.match(conflict.message, /Changed elsewhere/);
    assert.match(conflict.notice, /latest version was loaded and your edits were kept/);
    deep(conflictCalls.map(call => call.method), ["PUT", undefined]);
    deep([conflict.draft.notes, conflict.draft.kcal_target, conflict.draft.goal_weight_kg, conflict.draft.version],
      ["Mine", 1700, 64, 5]);

    const conflictNoReload = await healthProfile.saveProfileDraft({
      request: (_path, _body, method) => method === "PUT"
        ? Promise.reject(new api.APIError(409, "This row changed since you loaded it"))
        : Promise.reject(new Error("offline")),
      view: profileView(), baseline: DRAFT_BASE, draft: { ...DRAFT_BASE, notes: "Mine" }, now: TODAY,
    });
    ok(!conflictNoReload.ok); eq(conflictNoReload.conflict, true);
    eq(conflictNoReload.draft, undefined);

    const mappedCalls = [];
    const mapped = await healthProfile.saveProfileDraft({
      request: (...args) => { mappedCalls.push(args);
        return Promise.reject(new api.APIError(422, "kcal_target is below the safe floor of 1300 kcal/day.")); },
      view: profileView(), baseline: DRAFT_BASE, draft: { ...DRAFT_BASE, kcal_target: 1700 }, now: TODAY,
    });
    ok(!mapped.ok); eq(mapped.conflict, false); eq(mappedCalls.length, 1);
    assert.match(mapped.fields.kcal_target, /safe floor/);

    const noFloorCalls = [];
    const noFloor = await healthProfile.saveProfileDraft({
      request: (...args) => { noFloorCalls.push(args); return Promise.resolve({}); },
      view: profileView(null), baseline: healthProfile.toProfileDraft(profileView(null)),
      draft: { ...healthProfile.toProfileDraft(profileView(null)), kcal_target: 1800 }, now: TODAY,
    });
    ok(!noFloor.ok); deep(noFloorCalls, []);
    assert.match(noFloor.fields.kcal_target, /needs HealthHub sex, birthdate, height and start weight/);

    const connCalls = [];
    const connection = await healthProfile.saveProfileDraft({
      request: (...args) => { connCalls.push(args[2] ?? undefined);
        return Promise.reject(new api.APIError(409, "Connect HealthHub under Accounts first.")); },
      view: profileView(), baseline: DRAFT_BASE, draft: { ...DRAFT_BASE, kcal_target: 1700 }, now: TODAY,
    });
    ok(!connection.ok); eq(connection.conflict, false);
    eq(connection.message, "Connect HealthHub under Accounts first."); deep(connCalls, ["PUT"]);
    assert.match(healthProfile.profileErrorText(new api.APIError(409, "Connect HealthHub under Accounts first.")),
      /^Connect HealthHub under Accounts first\.$/);
  });

  it("loads profile with /health/goals, surfaces gain-goal failures and forwards 401", async () => {
    const calls = [], errors = [];
    const good = await healthProfile.loadProfileTabData(async path => { calls.push(path);
      if (path.includes("/health/goals")) return [{ id: 2, metric: "weight_kg", start_value: 60, target_value: 70, status: "active" }];
      return profileView(); }, "mila", error => errors.push(error));
    ok(good.profile); eq(good.gainGoalActive, true); eq(good.goalsProblem, ""); deep(errors, []);
    deep(calls.sort(), ["/health/goals?person=mila", "/health/profile?person=mila"]);
    const bad = await healthProfile.loadProfileTabData(async path => {
      if (path.includes("/health/goals")) throw new api.APIError(401, "Sign in to continue");
      return profileView(); }, "", error => errors.push(error));
    eq(bad.gainGoalActive, false); eq(bad.goalsProblem, "Sign in to continue");
    eq(errors.length, 1); eq(errors[0].status, 401);
    const html = renderToStaticMarkup(createElement(healthProfile.ProfileEditor, {
      view: profileView(), draft: DRAFT_BASE, baseline: DRAFT_BASE, goalsProblem: "Sign in to continue",
      onChange: noop, onSave: noop, onDiscard: noop }));
    assert.match(html, /Could not check active weight-gain goals: Sign in to continue/);
  });

  it("renders the split editor connected/disconnected with inline field errors and dirty SaveBar", () => {
    const common = { view: profileView(), draft: DRAFT_BASE, baseline: DRAFT_BASE, onChange: noop, onSave: noop, onDiscard: noop };
    const html = renderToStaticMarkup(createElement(healthProfile.ProfileEditor, common));
    for (const text of ["Biflok profile", "HealthHub profile", "Quiet hours start", "Partner person key",
      "Health Matrix room id", "How I want to be coached", "Morning brief", "Evening review",
      "Calorie target (kcal)", "Protein floor (g)", "Goal weight (kg)", "Target rate (kg per week)",
      "Connected to HealthHub as @ada:test.", "sex female", "read-only here"]) assert.ok(html.includes(text), text);
    assert.match(html, /<input readOnly="" value="ada"\/>/);
    assert.match(html, /value="22:00"/);
    assert.match(html, /0[.,]5 kg per week to lose/);
    assert.doesNotMatch(html, /Coach tone<\/span><select[^>]*disabled/);
    assert.match(html, /<button type="button" class="action" disabled="">Save<\/button>/);
    const dirtyHtml = renderToStaticMarkup(createElement(healthProfile.ProfileEditor, {
      ...common, draft: { ...DRAFT_BASE, notes: "Edited" },
    }));
    assert.match(dirtyHtml, /<button type="button" class="action">Save<\/button>/);

    const offHtml = renderToStaticMarkup(createElement(healthProfile.ProfileEditor, {
      ...common, view: profileView(null), draft: healthProfile.toProfileDraft(profileView(null)),
      baseline: healthProfile.toProfileDraft(profileView(null)),
    }));
    assert.match(offHtml, /HealthHub is not connected/);
    assert.match(offHtml, /href="#\/me\/accounts"/);
    assert.match(offHtml, /Connect HealthHub under Connected accounts to edit the fields below/);
    assert.match(offHtml, /Coach tone<\/span><select[^>]*disabled=""/);
    assert.match(offHtml, /<textarea(?![^>]*disabled)[^>]*>/);
    assert.doesNotMatch(offHtml, /From HealthHub \(read-only here\)/);

    const errorHtml = renderToStaticMarkup(createElement(healthProfile.ProfileEditor, {
      ...common, fields: { kcal_target: "Calorie target 900 is below the safe floor of 1660 kcal/day.",
        quiet_start: "Quiet hours cannot overlap." }, problem: "Check the highlighted fields.",
      notice: "Changed elsewhere. The latest version was loaded and your edits were kept; review and save again.",
    }));
    assert.match(errorHtml, /role="alert"[^>]*>Calorie target 900 is below the safe floor/);
    assert.match(errorHtml, /Quiet hours cannot overlap\./);
    assert.match(errorHtml, /Changed elsewhere\. The latest version was loaded/);
    assert.match(errorHtml, /Check the highlighted fields\./);
    assert.match(renderToStaticMarkup(createElement(healthProfile.HealthProfileTab, { request: noop, errors: noop })),
      /Loading your health profile/);
  });

  it("wires the Profile tab into the shell and uses leave guards and the split API", () => {
    const tabsSource = read("src/pages/health/tabs.tsx");
    assert.match(tabsSource, /import \{ HealthProfileTab \} from "\.\/profile";/);
    assert.match(tabsSource, /case "profile": return <HealthProfileTab request=\{request\} errors=\{errors\} person=\{person\} \/>;/);
    const source = read("src/pages/health/profile.tsx");
    for (const marker of ['"/health/profile"', '"PUT"', '"/health/goals"', "healthPath(person,",
      "useLeaveGuard(dirty && !saving", "hasActiveGainGoal", "safeKcalFloor", "mergeProfileConflict",
      "loadProfileTabData", "clearProfileFieldErrors", "SaveBar", 'hint={`Positive means losing weight:']) {
      ok(source.includes(marker), `profile missing ${marker}`);
    }
    ok(!/HealthProfileTab.*placeholder/.test(tabsSource));
  });
});
