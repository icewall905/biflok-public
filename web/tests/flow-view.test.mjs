// W2-63 flow view model: lanes, grouping past GROUP_AT, live edges, outputs and labels.
import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import { after, before, describe, it } from "node:test";
import { createServer } from "vite";

const root = fileURLToPath(new URL("..", import.meta.url));
let server;
let flow;
before(async () => {
  server = await createServer({ root, configFile: false, logLevel: "error", appType: "custom",
    server: { middlewareMode: true, ws: false }, optimizeDeps: { noDiscovery: true, include: [] } });
  flow = await server.ssrLoadModule("/src/lib/flow-view.ts");
});
after(async () => { await server.close(); });

const bees = [
  { id: "planner", name: "Planner", state: "running", automation_id: 1, text: "Writing the brief" },
  { id: "sentinel", name: "Monitor", state: "idle" },
  { id: "scout", name: "Researcher", state: "idle" },
];
const auto = (id, extra = {}) => ({ id, title: `A${id}`, bee_id: "sentinel", status: "active", person_key: "mila",
  trigger: { type: "schedule", rrule: "FREQ=DAILY;BYHOUR=6" }, delivery: { mode: "inbox" }, ...extra });

describe("flow view model", () => {
  it("is empty with no automations, and leaves done ones out", () => {
    assert.equal(flow.buildFlow([], bees).empty, true);
    assert.equal(flow.buildFlow([auto(1, { status: "done" })], bees).empty, true);
  });

  it("builds four lanes, groups triggers and outputs by kind, and lights the running path", () => {
    const result = flow.buildFlow([
      auto(1, { bee_id: "planner", delivery: { mode: "notify", channels: ["chat", "matrix"] } }),
      auto(2, { trigger: { type: "webhook", secret_ref: "x" } }),
      auto(3, { probe: { kind: "rss" } }),
    ], bees);
    assert.deepEqual(result.lanes.trigger.map(node => node.label), ["Schedule", "Webhook", "Check (probe)"]);
    assert.deepEqual(result.lanes.output.map(node => node.label).sort(), ["Chat", "Matrix", "Morning brief"]);
    assert.equal(result.lanes.agent[0].id, "agent:planner");
    const live = result.edges.filter(edge => edge.live).map(edge => `${edge.from}>${edge.to}`).sort();
    assert.deepEqual(live, ["agent:planner>output:chat", "agent:planner>output:matrix", "automation:1>agent:planner",
      "trigger:schedule>automation:1"]);
    assert.equal(result.lanes.automation.find(node => node.id === "automation:3").detail, "Checks rss");
  });

  it("groups automations per agent past GROUP_AT, so 60 still fit", () => {
    const many = Array.from({ length: 60 }, (_, index) => auto(index + 1, { bee_id: index % 2 ? "sentinel" : "scout" }));
    const result = flow.buildFlow(many, bees);
    assert.equal(result.grouped, true);
    assert.equal(result.lanes.automation.length, 2);
    assert.deepEqual(result.lanes.automation.map(node => node.detail), ["30 automations", "30 automations"]);
    assert.equal(flow.buildFlow(many.slice(0, 10), bees).grouped, false);
  });

  it("names the owner when titles repeat, and says the state in words", () => {
    const result = flow.buildFlow([auto(1, { title: "Brief", bee_id: "planner" }), auto(2, { title: "Brief", person_key: "pia" })], bees);
    assert.match(result.lanes.automation[0].detail, / · mila$/);
    assert.equal(flow.nodeLabel(result.lanes.automation[0]), `Brief: ${result.lanes.automation[0].detail}, working now`);
  });
});

describe("board helpers (W2-23)", () => {
  let board;
  before(async () => { board = await server.ssrLoadModule("/src/lib/board.ts"); });
  const bees = [{ id: "scout", name: "Researcher" }, { id: "sentinel", name: "Monitor" }];
  it("finds mentioned agents by name or id, once each", () => {
    assert.deepEqual(board.mentionedAgents("@researcher and @scout, also @Monitor and @nobody", bees), ["scout", "sentinel"]);
    assert.deepEqual(board.mentionedAgents("no mentions", bees), []);
  });
  it("splits a body into text and mention parts", () => {
    assert.deepEqual(board.bodyParts("Hi @Researcher!"), [
      { text: "Hi ", mention: false }, { text: "@Researcher", mention: true }, { text: "!", mention: false }]);
  });
  it("uses the spec's board routes", async () => {
    const { readFileSync } = await import("node:fs");
    const source = readFileSync(new URL("../src/lib/board.ts", import.meta.url), "utf8");
    for (const route of ["/hive/board/threads", "/posts`", "/reactions`", "/hide`"]) assert.ok(source.includes(route), route);
  });
});

describe("research report rendering (W2-32)", () => {
  let research;
  before(async () => { research = await server.ssrLoadModule("/src/lib/hive-research.ts"); });
  it("parses headings, lists, emphasis, links and citations, and never raw HTML", () => {
    const blocks = research.parseMarkdown("# Answer\nHeat pumps work [1][2].\n\n- **Cost**: low [3]\n- <script>x</script>\n\nSee [docs](https://example.org/a).");
    assert.equal(blocks[0].t, "h");
    assert.deepEqual(blocks[1].v.filter(part => part.t === "cite").map(part => part.n), [1, 2]);
    assert.equal(blocks[2].t, "ul");
    assert.equal(blocks[2].items[0][0].t, "b");
    assert.deepEqual(blocks[2].items[1], [{ t: "text", v: "<script>x</script>" }]);
    assert.equal(blocks[3].v[1].t, "link");
    assert.equal(blocks[3].v[1].href, "https://example.org/a");
  });
  it("does not turn javascript: links into links", () => {
    const parts = research.parseInline("[x](javascript:alert(1))");
    assert.ok(parts.every(part => part.t !== "link"));
  });
  it("finds citations without a source (G19) and maps stages to progress", () => {
    assert.deepEqual(research.missingCitations("a [1] b [4] c [4]", [{ n: 1 }, { n: 2 }]), [4]);
    assert.equal(research.stepIndex("gathering"), 1);
    assert.equal(research.stepIndex("done"), 4);
  });
});

describe("team rules in the editor (W2-43, mirrors G17)", () => {
  let teams;
  before(async () => { teams = await server.ssrLoadModule("/src/lib/teams.ts"); });
  const m = (bee_id, role) => ({ bee_id, role });
  it("accepts each protocol's minimum line-up", () => {
    assert.equal(teams.teamProblem("debate", [m("a", "side_a"), m("b", "side_b"), m("c", "judge")]), "");
    assert.equal(teams.teamProblem("red_team", [m("a", "author"), m("b", "critic")]), "");
    assert.equal(teams.teamProblem("parallel_reconcile", [m("a", "member"), m("b", "member"), m("c", "reconciler")]), "");
    assert.equal(teams.teamProblem("review_board", [m("a", "author"), m("b", "reviewer"), m("c", "reviewer")]), "");
  });
  it("explains what's missing or wrong", () => {
    assert.match(teams.teamProblem("debate", [m("a", "side_a"), m("c", "judge")]), /one Side B/);
    assert.match(teams.teamProblem("review_board", [m("a", "author"), m("b", "reviewer")]), /two Reviewers/);
    assert.match(teams.teamProblem("debate", [m("", "side_a")]), /Pick an agent/);
    assert.match(teams.teamProblem("red_team", [m("a", "author"), m("a", "critic"), m("a", "critic")]), /twice/);
    assert.match(teams.teamProblem("red_team", [m("a", "author"), m("b", "judge")]), /Judge doesn't take part/);
  });
  it("starts each protocol with one slot per required role", () => {
    assert.deepEqual(teams.startingMembers("review_board").map(member => member.role), ["author", "reviewer", "reviewer"]);
  });
});

describe("pet personality helpers (W2-51..53)", () => {
  let pets;
  before(async () => { pets = await server.ssrLoadModule("/src/lib/pets.ts"); });
  it("splits list fields within the PetSelf limits", () => {
    assert.deepEqual(pets.splitList("rain, flowers,, rain, naps", "likes"), ["rain", "flowers", "naps"]);
    assert.equal(pets.splitList(Array.from({ length: 12 }, (_, i) => `t${i}`).join(","), "traits").length, 8);
  });
  it("asks for the essentials of a kick-off personality", () => {
    const seed = pets.emptySelf();
    assert.match(pets.seedProblem(seed), /who they are/);
    assert.equal(pets.seedProblem({ ...seed, summary: "A bee", traits: ["curious"], likes: ["rain"] }), "");
  });
  it("keeps cadence within 1–24 a day and 1–4 an hour, in words", () => {
    assert.deepEqual(pets.clampCadence({ per: "hour", turns: 9 }), { per: "hour", turns: 4 });
    assert.equal(pets.cadenceWords({ per: "hour", turns: 2 }), "Every 30 minutes");
    assert.equal(pets.cadenceWords({ per: "day", turns: 3 }), "3 turns a day");
  });
  it("shows growth against the seed and explains changes", () => {
    const seed = { ...pets.emptySelf(), likes: ["rain", "wind"] };
    const now = { ...seed, likes: ["rain", "thunder"] };
    assert.deepEqual(pets.growth(seed, now), [{ field: "likes", added: ["thunder"], dropped: ["wind"] }]);
    assert.equal(pets.changeLine({ field: "likes", op: "add", value: "thunder", why: "it was loud and exciting" }),
      "added “thunder” to likes, because it was loud and exciting");
  });
});

describe("live Hive events (W2-62 client)", () => {
  let events;
  before(async () => { events = await server.ssrLoadModule("/src/lib/hive-events.ts"); });
  it("reads the server's envelope and ignores unknown kinds and bad JSON", () => {
    const event = events.parseEvent("board.posted", JSON.stringify({ id: "b-3", kind: "board.posted", at: "x", person_key: null, data: { thread_id: 4 } }));
    assert.deepEqual(event, { kind: "board.posted", id: "b-3", at: "x", data: { thread_id: 4 } });
    assert.equal(events.parseEvent("nope", "{}"), null);
    assert.equal(events.parseEvent("bee.state", "{not json"), null);
    assert.equal(events.parseEvent("reset", "").kind, "reset");
  });
  it("backs off from 2 s to at most 5 minutes", () => {
    assert.equal(events.retryDelay(1), 2000);
    assert.equal(events.retryDelay(3), 8000);
    assert.equal(events.retryDelay(20), 300000);
  });
});

describe("always-on activity text (W2-64)", () => {
  let view, mood;
  before(async () => {
    view = await server.ssrLoadModule("/src/lib/hive-view.ts");
    mood = await server.ssrLoadModule("/src/ui/mood.ts");
  });
  const now = Date.parse("2026-12-15T12:00:00Z");
  it("has a non-empty line for every state, with and without text", () => {
    for (const state of [...Object.keys(view.ACTIVITY_COPY), "idle", "running", "done", "needs_you", "weird"]) {
      for (const text of ["", "Checking 4 releases"]) {
        const line = view.beeLine({ state, text, next_run_at: null, automations: 0 }, now);
        assert.ok(line.trim().length > 0, `${state}/${text}`);
      }
    }
  });
  it("words probe, team and pet states", () => {
    assert.equal(view.beeLine({ state: "probing", text: "Checking 4 releases", automations: 1 }, now), "Checking 4 releases");
    assert.equal(view.beeLine({ state: "probe_changed", text: "Home Assistant 2026.12.2", automations: 1 }, now), "Spotted a change: Home Assistant 2026.12.2");
    assert.equal(view.beeLine({ state: "in_team", text: "", automations: 0 }, now), "Talking it over with a team…");
    assert.equal(view.beeLine({ state: "pottering", text: "", automations: 0, mood: "sleepy" }, now), "Pottering about · feeling sleepy");
  });
  it("folds the new states into the four faces", () => {
    assert.equal(mood.normaliseState("in_team"), "running");
    assert.equal(mood.normaliseState("probe_changed"), "done");
    assert.equal(mood.normaliseState("asleep"), "idle");
    assert.equal(mood.normaliseState(undefined), "idle");
  });
});

describe("probe stage in the automation form (W2-14)", () => {
  let view;
  before(async () => { view = await server.ssrLoadModule("/src/lib/automations-view.ts"); });
  it("round-trips a stored probe through the form", () => {
    const stored = { kind: "github_release", repo: "home-assistant/core", include_prereleases: false, every_minutes: 60, url: null };
    const form = view.probeToForm(stored);
    assert.deepEqual(form, { kind: "github_release", repo: "home-assistant/core", include_prereleases: "false", every_minutes: "60" });
    assert.deepEqual(view.formToProbe(form).probe, { kind: "github_release", repo: "home-assistant/core", every_minutes: 60 });
  });
  it("keeps the five-minute floor and needs a kind", () => {
    assert.match(view.formToProbe({ kind: "rss", url: "https://x.dk/feed", every_minutes: "2" }).error, /5 minutes/);
    assert.match(view.formToProbe({ kind: "" }).error, /what to watch/);
    assert.equal(view.formToProbe(null).probe, null);
  });
});

describe("default mood stays quiet (W2-24)", () => {
  it("doesn't append the resting mood", async () => {
    const view = await server.ssrLoadModule("/src/lib/hive-view.ts");
    assert.equal(view.beeLine({ state: "running", text: "Reading", automations: 1, mood: "content" }, 0), "Reading");
  });
});

describe("team rules follow hive/teams.py PROTOCOL_RULES", () => {
  it("allows several members on one debate side", async () => {
    const teams = await server.ssrLoadModule("/src/lib/teams.ts");
    const m = (bee_id, role) => ({ bee_id, role });
    assert.equal(teams.teamProblem("debate", [m("a", "side_a"), m("b", "side_a"), m("c", "side_b"), m("d", "judge")]), "");
    assert.match(teams.teamProblem("debate", [m("a", "side_a"), m("c", "side_b"), m("d", "judge"), m("e", "judge")]), /exactly one Judge/);
  });
});
