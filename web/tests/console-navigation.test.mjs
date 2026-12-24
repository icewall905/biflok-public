// SOL-18 navigation contract: the ordered sidebar branches, their leaves and the palette.
//
// Run from `web/`: `node --test tests/console-navigation.test.mjs`. The console modules are
// TypeScript + JSX, so they load through Vite's SSR loader in middleware mode. Dependency
// discovery is skipped (`noDiscovery`) because every module is imported by path, and the dev
// server is closed in teardown.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { after, before, describe, it } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

const root = fileURLToPath(new URL("..", import.meta.url));

let server;
let pages;
let router;
let settings;
let Sidebar;
let Breadcrumb;

before(async () => {
  server = await createServer({
    root,
    configFile: false,
    logLevel: "error",
    appType: "custom",
    server: { middlewareMode: true, ws: false },
    optimizeDeps: { noDiscovery: true, include: [] },
  });
  pages = await server.ssrLoadModule("/src/shell/pages.tsx");
  router = await server.ssrLoadModule("/src/lib/router.tsx");
  settings = await server.ssrLoadModule("/src/settings/index.tsx");
  ({ Sidebar } = await server.ssrLoadModule("/src/shell/sidebar.tsx"));
  ({ Breadcrumb } = await server.ssrLoadModule("/src/shell/breadcrumb.tsx"));
});

after(async () => {
  await server.close();
});

/** [section, leaf ids] per rendered branch, the shape the sidebar paints. */
const branchesOf = model => model.branches.map(branch => [branch.label, branch.leaves.map(leaf => leaf.id)]);
const leavesOf = model => model.branches.flatMap(branch => branch.leaves);
const entryIds = entries => entries.map(entry => entry.id.slice(0, entry.id.indexOf(":")));

const SETTINGS_LEAVES = [
  "settings.tools",
  "settings.home-assistant",
  "settings.device-control",
  "settings.music",
  "settings.matrix",
  "settings.household-alerts",
  "settings.memory",
];

const ADMIN_BRANCHES = [
  ["Planner", ["today", "planner.week", "planner.reminders", "planner.watches", "planner.packages", "planner.research"]],
  ["Home Assistant", ["house", "settings.home-assistant", "settings.device-control", "settings.household-alerts"]],
  ["Media", ["settings.music", "media.animal-sounds"]],
  ["People", ["people", "me.find", "people.voices", "people.voiceid"]],
  ["Memory", ["me.knowledge", "memory", "memory.household", "memory.audit", "settings.memory"]],
  ["Bees", ["hive.bees", "hive.bees.new", "me.assistant"]],
  ["Hive", ["hive", "hive.board", "hive.research", "hive.teams", "hive.automations", "hive.changes"]],
  ["Pets", ["hive.pets"]],
  ["Integrations", ["me.accounts", "me.notifications", "settings.tools", "settings.matrix"]],
  ["Monitoring", ["monitor.status", "monitor.turns", "monitor.performance", "monitor.bridges",
    "monitor.evaluation", "monitor.queue", "lab", "me.activity"]],
  ["Settings", ["settings"]],
];

const BASIC_BRANCHES = [
  ["Planner", ["today", "planner.week", "planner.reminders", "planner.watches", "planner.packages", "planner.research"]],
  ["Media", ["media.animal-sounds"]],
  ["People", ["me.find"]],
  ["Memory", ["me.knowledge"]],
  ["Bees", ["me.assistant"]],
  ["Integrations", ["me.accounts", "me.notifications"]],
  ["Monitoring", ["me.activity"]],
];

const FULL_ACCESS = { colony: true, missions: true, capacity: true };
const BASIC_ACCESS = { colony: true, missions: true, capacity: false };
const UNLINKED_ADMIN_ACCESS = { colony: true, missions: false, capacity: true };
const NO_ACCESS = { colony: false, missions: false, capacity: false };

const ROUTE_PATTERNS = [
  ["hive", "/hive"],
  ["hive.automations", "/hive/automations"],
  ["hive.automations.new", "/hive/automations/new"],
  ["hive.automation", "/hive/automations/:id"],
  ["hive.automation.edit", "/hive/automations/:id/edit"],
  ["hive.automation.runs", "/hive/automations/:id/runs"],
  ["hive.automation.run", "/hive/automations/:id/runs/:run"],
  ["hive.automation.history", "/hive/automations/:id/history"],
  ["hive.changes", "/hive/changes"],
  ["hive.board", "/hive/board"],
  ["hive.board.forum", "/hive/board/f/:slug"],
  ["hive.board.messages", "/hive/board/messages"],
  ["hive.board.conversation", "/hive/board/messages/:id"],
  ["hive.board.search", "/hive/board/search"],
  ["hive.board.members", "/hive/board/members"],
  ["hive.board.thread", "/hive/board/:id"],
  ["hive.research", "/hive/research"],
  ["hive.research.report", "/hive/research/:id"],
  ["hive.teams", "/hive/teams"],
  ["hive.teams.new", "/hive/teams/new"],
  ["hive.team", "/hive/teams/:id"],
  ["hive.team.edit", "/hive/teams/:id/edit"],
  ["hive.team.run", "/hive/team-runs/:id"],
  ["hive.pets", "/hive/pets"],
  ["hive.pets.new", "/hive/pets/new"],
  ["hive.pet", "/hive/pets/:id"],
  ["mailtriage.mailbox", "/mail"],
  ["mailtriage.overview", "/mail/postmaster"],
  ["mailtriage.activity", "/mail/activity"],
  ["mailtriage.sent", "/mail/sent"],
  ["mailtriage.item", "/mail/items/:id"],
  ["mailtriage.settings.index", "/mail/settings"],
  ["mailtriage.settings", "/mail/settings/:profileId"],
  ["calendar", "/me/calendar"],
  ["calendar.settings", "/me/calendar/settings"],
  ["hive.bees", "/hive/bees"],
  ["assistants", "/hive/bees/home-assistant"],
  ["assistants.shared", "/hive/bees/home-assistant/instructions"],
  ["assistants.routing", "/hive/bees/home-assistant/routing"],
  ["hive.bees.new", "/hive/bees/new"],
  ["hive.bee", "/hive/bees/:id"],
  ["hive.bee.edit", "/hive/bees/:id/edit"],
  ["hive.bee.runs", "/hive/bees/:id/runs"],
  ["hive.bee.history", "/hive/bees/:id/history"],
  ["bees.bee", "/bees/:id"],
  ["bees.bee.tab", "/bees/:id/:tab"],
  ["home", "/home"],
  ["chat", "/chat"],
  ["today", "/today"],
  ["health.overview", "/health"],
  ["health.tab", "/health/:tab"],
  ["colony", "/colony"],
  ["missions", "/missions"],
  ["missions.detail", "/missions/:id"],
  ["planner.week", "/planner/week"],
  ["planner.reminders", "/planner/reminders"],
  ["planner.watches", "/planner/watches"],
  ["planner.packages", "/planner/packages"],
  ["planner.research", "/planner/research"],
  ["planner.research-result", "/planner/research/:id"],
  ["me.assistant", "/me/assistant"],
  ["me.knowledge", "/me/knowledge"],
  ["me.activity", "/me/activity"],
  ["me.notifications", "/me/notifications"],
  ["me.accounts", "/me/accounts"],
  ["media.animal-sounds", "/media/animal-sounds"],
  ["house", "/house"],
  ["me.find", "/find-my"],
  ["people", "/people"],
  ["people.voices", "/people/voices"],
  ["people.voiceid", "/people/voice-id"],
  ["people.person", "/people/:key/:tab"],
  ["memory", "/memory"],
  ["memory.household", "/memory/household"],
  ["memory.audit", "/memory/audit"],
  ["lab", "/lab"],
  ["monitor.turns", "/monitor/turns"],
  ["monitor.turn", "/monitor/turns/:turn"],
  ["monitor.queue", "/monitor/queue"],
  ["monitor.performance", "/monitor/performance"],
  ["monitor.bridges", "/monitor/bridges"],
  ["monitor.evaluation", "/monitor/evaluation"],
  ["monitor.status", "/monitor/status"],
  ["settings", "/settings"],
  ["settings.appearance", "/settings/appearance"],
  ["settings.models", "/settings/models"],
  ["settings.conversation", "/settings/conversation"],
  ["settings.prompts", "/settings/prompts"],
  ["settings.tools", "/settings/tools"],
  ["settings.desktop", "/settings/desktop"],
  ["settings.memory", "/settings/memory"],
  ["settings.voice", "/settings/voice"],
  ["settings.speech", "/settings/speech"],
  ["settings.home-assistant", "/settings/home-assistant"],
  ["settings.voice-id", "/settings/voice-id"],
  ["settings.device-control", "/settings/device-control"],
  ["settings.music", "/settings/music"],
  ["settings.household-alerts", "/settings/household-alerts"],
  ["settings.matrix", "/settings/matrix"],
  ["settings.sign-ins", "/settings/sign-ins"],
  ["settings.tokens", "/settings/tokens"],
  ["settings.locale", "/settings/locale"],
  ["settings.history", "/settings/history"],
  ["invite", "/invite/:token"],
];

const DETAIL_ROUTES = [
  { id: "hive.board.forum", params: { slug: "general" }, opensFrom: "hive.board" },
  { id: "hive.board.thread", params: { id: "7" }, opensFrom: "hive.board" },
  { id: "hive.board.conversation", params: { id: "4" }, opensFrom: "hive.board" },
  { id: "hive.research.report", params: { id: "3" }, opensFrom: "hive.research" },
  { id: "hive.teams.new", params: {}, opensFrom: "hive.teams" },
  { id: "hive.team", params: { id: "plan-review" }, opensFrom: "hive.teams" },
  { id: "hive.team.edit", params: { id: "plan-review" }, opensFrom: "hive.teams" },
  { id: "hive.team.run", params: { id: "4" }, opensFrom: "hive.teams" },
  { id: "hive.pets.new", params: {}, opensFrom: "hive.pets" },
  { id: "hive.pet", params: { id: "pip" }, opensFrom: "hive.pets" },
  { id: "people.person", params: { key: "mila", tab: "preferences" }, opensFrom: "people" },
  { id: "monitor.turn", params: { turn: "12" }, opensFrom: "monitor.turns" },
  { id: "planner.research-result", params: { id: "r-42" }, opensFrom: "planner.research" },
  { id: "missions.detail", params: { id: "fixture" }, opensFrom: "missions" },
  { id: "hive.automation", params: { id: "4" }, opensFrom: "hive.automations" },
  { id: "hive.automation.edit", params: { id: "4" }, opensFrom: "hive.automations" },
  { id: "hive.automation.runs", params: { id: "4" }, opensFrom: "hive.automations" },
  { id: "hive.automation.run", params: { id: "4", run: "9" }, opensFrom: "hive.automations" },
  { id: "hive.automation.history", params: { id: "4" }, opensFrom: "hive.automations" },
  { id: "hive.bee", params: { id: "scout" }, opensFrom: "hive.bees" },
  { id: "bees.bee", params: { id: "kitchen" }, opensFrom: "hive.bees" },
  { id: "bees.bee.tab", params: { id: "kitchen", tab: "tools" }, opensFrom: "hive.bees" },
  { id: "hive.bee.edit", params: { id: "scout" }, opensFrom: "hive.bees" },
  { id: "hive.bee.runs", params: { id: "scout" }, opensFrom: "hive.bees" },
  { id: "hive.bee.history", params: { id: "scout" }, opensFrom: "hive.bees" },
  { id: "mailtriage.overview", params: {}, opensFrom: "mailtriage.mailbox" },
  { id: "mailtriage.activity", params: {}, opensFrom: "mailtriage.mailbox" },
  { id: "mailtriage.sent", params: {}, opensFrom: "mailtriage.mailbox" },
  { id: "mailtriage.item", params: { id: "12" }, opensFrom: "mailtriage.mailbox" },
  { id: "mailtriage.settings.index", params: {}, opensFrom: "mailtriage.mailbox" },
  { id: "mailtriage.settings", params: { profileId: "3" }, opensFrom: "mailtriage.mailbox" },
  { id: "health.tab", params: { tab: "profile" }, opensFrom: "health.overview" },
];

function renderSidebar({ model = pages.buildNav(), activeId, activeSection, role = "admin" } = {}) {
  return renderToStaticMarkup(createElement(Sidebar, {
    nav: model,
    activeId,
    activeSection,
    theme: "dark",
    onTheme() {},
    onPalette() {},
    onSignOut() {},
    onNavigate() {},
    user: { username: "ada", role },
  }));
}

/** The sidebar's <nav> only: the palette trigger and the foot are outside it. */
function navOnly(html) {
  const start = html.indexOf("<nav>");
  const end = html.indexOf("</nav>", start);
  assert.ok(start !== -1 && end > start, "the sidebar renders one nav element");
  return html.slice(start, end);
}

/** Each rendered expanded branch's children block; a block must never be empty. */
function childrenBlocks(nav) {
  const marker = 'class="nav-children"';
  const blocks = [];
  for (let at = nav.indexOf(marker); at !== -1; at = nav.indexOf(marker, at + 1)) {
    const end = nav.indexOf("</div>", at);
    const block = nav.slice(at, end === -1 ? nav.length : end);
    assert.match(block, /<a /, "a rendered branch never has an empty children block");
    blocks.push(block);
  }
  return blocks;
}

function sidebarLinks(nav) {
  return [...nav.matchAll(/<a ([^>]*)>/g)].map(match => match[1]);
}

describe("SOL-18 sidebar", () => {
  it("renders the grouped branches (home, agents, system) with the exact admin leaves", () => {
    const model = pages.buildNav();
    assert.deepEqual(branchesOf(model), ADMIN_BRANCHES);
    assert.equal(model.branches.length, ADMIN_BRANCHES.length);
    assert.deepEqual(pages.navSections, [
      "Planner", "Home Assistant", "Media", "People", "Memory", "Bees", "Hive", "Pets", "Colony", "Missions",
      "Integrations", "Monitoring", "Settings",
    ]);
    assert.deepEqual(pages.navGroups.flatMap(group => group.sections), pages.navSections, "every branch has one heading");
    assert.deepEqual([...new Set(model.branches.map(branch => branch.group))], ["Home", "Agents", "System"]);
    const nav = navOnly(renderSidebar({ model }));
    const headings = [...nav.matchAll(/class="nav-heading"[^>]*>([^<]+)</g)].map(match => match[1]);
    assert.deepEqual(headings, ["Home", "Agents", "System"]);
  });

  it("unfolds Overview, Chat, Mail, Calendar and Health above the branches", () => {
    const model = pages.buildNav();
    assert.equal(model.home.id, "home");
    assert.equal(model.home.to, "/home");
    assert.deepEqual(model.primary.map(leaf => leaf.id), ["mailtriage.mailbox", "calendar", "health.overview"]);
    const nav = navOnly(renderSidebar({ model }));
    const order = ["#/home", "#/chat", "#/mail", "#/me/calendar", "#/health"]
      .map(href => nav.indexOf(`href="${href}"`));
    assert.ok(order.every(at => at !== -1), "every unfolded page is a direct link");
    assert.deepEqual([...order].sort((a, b) => a - b), order, "Overview leads, in the asked order");
    assert.ok(order.at(-1) < nav.indexOf('<div class="nav-group"'), "above the branch list");
    assert.deepEqual(pages.buildNav({ admin: false }).primary.map(leaf => leaf.id), ["health.overview"],
      "a Basic session sees Health but not Mail or Calendar");
    assert.equal(pages.buildNav({ admin: false }).home.id, "home", "a Basic session keeps Overview");
    assert.equal(pages.navBranchFor(router.route("home")), undefined, "Overview opens no branch");
    assert.equal(pages.navBranchFor(router.route("hive.board.thread")), "Hive");
    assert.equal(pages.navBranchFor(router.route("mailtriage.sent")), undefined);
    assert.equal(pages.navBranchFor(router.route("hive.bee")), "Bees");
    assert.equal(pages.navBranchFor(router.route("bees.bee")), "Bees");
    assert.equal(pages.navBranchFor(router.route("assistants.routing")), "Bees");
    assert.equal(pages.navBranchFor(router.route("hive.automations")), "Hive");
    assert.equal(pages.navBranchFor(router.route("hive.automation.run")), "Hive");
    assert.equal(pages.navBranchFor(router.route("planner.research-result")), "Planner");
  });

  it("renders the ordered branches for a Basic session", () => {
    const model = pages.buildNav({ admin: false });
    assert.deepEqual(branchesOf(model), BASIC_BRANCHES);
  });

  it("never lets a Basic session gain a household branch", () => {
    const leaves = leavesOf(pages.buildNav({ admin: false }));
    assert.equal(leaves.length, 13);
    for (const leaf of leaves) assert.notEqual(router.route(leaf.id).admin, true, `${leaf.id} is admin-only`);
    for (const id of ["people", "people.voices", "people.voiceid", "people.person",
      "assistants", "assistants.shared", "assistants.routing",
      "memory", "memory.household", "memory.audit", "settings.memory",
      "settings", "monitor.queue", "monitor.turns", "lab"]) {
      assert.ok(!leaves.some(leaf => leaf.id === id), `${id} stays out of a Basic sidebar`);
    }
    assert.deepEqual(pages.buildNav({ admin: false }).branches.map(branch => branch.label),
      ["Planner", "Media", "People", "Memory", "Bees", "Integrations", "Monitoring"]);
  });

  it("never renders an empty branch and never repeats a leaf", () => {
    for (const options of [{}, { admin: false }]) {
      const model = pages.buildNav(options);
      for (const branch of model.branches) {
        assert.ok(branch.leaves.length > 0, `${branch.label} renders only with a visible item`);
        assert.equal(branch.to, branch.leaves[0].to, `${branch.label} opens its first visible item`);
      }
      const ids = leavesOf(model).map(leaf => leaf.id);
      assert.equal(new Set(ids).size, ids.length, "no leaf appears twice across branches");
      assert.ok(!model.branches.some(branch => branch.label === "Colony"));
      assert.ok(!model.branches.some(branch => branch.label === "Missions"));
    }
  });

  it("keeps Chat above the branch list and outside the branches", () => {
    for (const options of [{}, { admin: false }]) {
      const model = pages.buildNav(options);
      assert.equal(model.chat.id, "chat");
      assert.equal(model.chat.to, "/chat");
      assert.equal(model.chat.section, "Chat");
      assert.equal(router.route("chat").section, "Chat");
      assert.ok(!leavesOf(model).some(leaf => leaf.id === "chat"));
    }
    const html = renderSidebar();
    assert.ok(html.indexOf('href="#/home"') < html.indexOf('href="#/chat"'), "Overview leads the sidebar");
    assert.ok(html.indexOf('href="#/chat"') > html.indexOf("Go to…"));
    assert.ok(html.indexOf('href="#/chat"') < html.indexOf('<div class="nav-branch"'));
  });

  it("opens a single-item branch directly and expands a multi-item branch", () => {
    const model = pages.buildNav();
    const collapsed = navOnly(renderSidebar({ model }));
    const buttons = collapsed.match(/class="nav-parent"/g) ?? [];
    assert.equal(buttons.length, model.branches.filter(branch => branch.leaves.length > 1).length);
    assert.equal(childrenBlocks(collapsed).length, 0, "nothing is expanded until a branch is opened");
    const settingsBranch = model.branches.find(branch => branch.label === "Settings");
    assert.equal(settingsBranch.leaves.length, 1);
    assert.ok(collapsed.includes(`href="#${settingsBranch.leaves[0].to}"`), "Settings links straight to its page");
    const parents = [...collapsed.matchAll(/<button[^>]*class="nav-parent"[^>]*>([\s\S]*?)<\/button>/g)]
      .map(match => match[1]);
    assert.equal(parents.length, 9);
    for (const parent of parents) assert.doesNotMatch(parent, /Settings/, "a one-item branch has no expandable parent");

    const expanded = navOnly(renderSidebar({ model, activeSection: "Planner" }));
    const [block] = childrenBlocks(expanded);
    assert.match(block, /href="#\/today"/);
    assert.match(block, /href="#\/planner\/reminders"/);
    assert.doesNotMatch(block, /href="#\/home"/, "Overview sits above the branches, not inside one");
    const control = /<button[^>]*aria-controls="([^"]+)"[^>]*>(?:(?!<\/button>)[\s\S])*?<span>Planner<\/span>/.exec(expanded);
    assert.ok(control, "the Planner branch is an expandable parent");
    assert.ok(expanded.includes(`id="${control[1]}"`), "the expanded panel carries the controlled id");
    assert.match(expanded, /aria-expanded="true"/);

    const basic = pages.buildNav({ admin: false });
    const basicHtml = renderSidebar({ model: basic, role: "viewer" });
    const basicNav = navOnly(basicHtml);
    assert.equal((basicNav.match(/class="nav-parent"/g) ?? []).length, 2);
    assert.ok(basicNav.includes('href="#/me/assistant"'));
    assert.ok(basicNav.includes('href="#/me/knowledge"'));
    assert.ok(!basicNav.includes("nav-people") && !basicNav.includes("nav-settings"));
    assert.match(basicHtml, /Basic access/);
  });

  it("marks only the current link and keeps the accessible labels", () => {
    const html = renderSidebar({ activeId: "today", activeSection: "Planner" });
    const nav = navOnly(html);
    assert.equal((nav.match(/aria-current="page"/g) ?? []).length, 1);
    const current = sidebarLinks(nav).filter(attrs => attrs.includes('aria-current="page"'));
    assert.equal(current.length, 1);
    assert.match(current[0], /href="#\/today"/);
    assert.equal((html.match(/aria-label="Console"/g) ?? []).length, 1);
    assert.match(html, /aria-label="Sign out"/);
    assert.match(html, /aria-label="Switch to (dark|light) theme"/);
    assert.match(html, /<span>Go to…<\/span>/);
  });

  it("labels Overview, My assistant and Memory settings without changing Settings labels", () => {
    assert.equal(router.route("home").label, "Overview");
    assert.equal(router.route("home").title, "Overview");
    assert.equal(router.route("home").path, "/home");
    assert.equal(router.route("me.assistant").label, "My assistant");
    assert.equal(router.route("me.assistant").title, "My assistant");
    assert.equal(pages.sidebarLabel(router.route("me.assistant")), "My assistant");
    assert.equal(router.route("settings.memory").label, "Memory");
    assert.equal(router.route("settings.memory").title, "Memory");
    assert.equal(pages.sidebarLabel(router.route("settings.memory")), "Memory settings");
    // The Settings picker names its sections from these same route labels.
    const picker = settings.settingsGroups.flatMap(group =>
      group.sections.map(section => [section.id, router.route(`settings.${section.id}`).label]));
    assert.deepEqual(picker.find(([id]) => id === "memory"), ["memory", "Memory"]);
    const model = pages.buildNav();
    assert.equal(model.home.label, "Overview");
    const sidebar = leavesOf(model);
    assert.equal(sidebar.find(leaf => leaf.id === "me.assistant").label, "My assistant");
    assert.equal(sidebar.find(leaf => leaf.id === "settings.memory").label, "Memory settings");
    assert.equal(sidebar.find(leaf => leaf.id === "settings.tools").label, "Tools");
  });

  it("only unhides the seven settings leaves named in the table", () => {
    for (const id of SETTINGS_LEAVES) assert.notEqual(router.route(id).hidden, true, `${id} is a sidebar leaf`);
    const others = router.routes.filter(spec => spec.id.startsWith("settings.") && !SETTINGS_LEAVES.includes(spec.id));
    assert.equal(others.length, 12);
    for (const spec of others) {
      assert.equal(spec.hidden, true, `${spec.id} stays contextual`);
      assert.equal(pages.inPalette(spec), true, `${spec.id} stays palette-searchable`);
      assert.equal(pages.inSidebar(spec), false);
    }
    assert.deepEqual(others.map(spec => spec.id), ["settings.appearance", "settings.models", "settings.conversation",
      "settings.prompts", "settings.desktop", "settings.voice", "settings.speech", "settings.voice-id", "settings.sign-ins",
      "settings.tokens", "settings.locale", "settings.history"]);
  });
});

describe("routes and links", () => {
  it("keeps all 104 route ids and patterns", () => {
    assert.equal(router.routes.length, 104);
    assert.deepEqual(router.routes.map(spec => [spec.id, spec.path]), ROUTE_PATTERNS);
    for (const spec of router.routes) {
      assert.ok(["Me", "Household", "Media", "System"].includes(spec.group), `${spec.id} keeps its group`);
      assert.ok(["me", "household", "system"].includes(spec.area), `${spec.id} keeps its area`);
      assert.ok([...pages.navSections, "Overview", "Chat", "Mail", "Calendar", "Health", "Sign-in"].includes(spec.section),
        `${spec.id} carries a SOL-18 section, not a heading`);
    }
  });

  it("resolves the five dynamic paths with their parameters", () => {
    const paths = [
      { id: "people.person", params: { key: "mila", tab: "preferences" }, path: "/people/mila/preferences" },
      { id: "monitor.turn", params: { turn: "12" }, path: "/monitor/turns/12" },
      { id: "planner.research-result", params: { id: "r-42" }, path: "/planner/research/r-42" },
      { id: "missions.detail", params: { id: "m 42/1" }, path: "/missions/m%2042%2F1" },
      { id: "invite", params: { token: "tok-1" }, path: "/invite/tok-1" },
    ];
    for (const item of paths) {
      assert.equal(router.pathFor(item.id, item.params), item.path);
      const match = router.matchRoute(item.path);
      assert.equal(match?.route.id, item.id);
      assert.deepEqual(match.params, item.params);
    }
    assert.equal(router.route("people.person").tabs.length, 9);
  });

  it("keeps every route reachable through the shell, picker, a detail link or login", () => {
    const model = pages.buildNav({ admin: true, access: FULL_ACCESS });
    const shell = new Set([model.home.id, model.chat.id, ...model.primary.map(leaf => leaf.id),
      ...leavesOf(model).map(leaf => leaf.id)]);
    const palette = new Set(entryIds(pages.paletteEntries(undefined, { admin: true, access: FULL_ACCESS })));
    const picker = new Set(["settings", ...settings.settingsGroups.flatMap(group =>
      group.sections.map(section => `settings.${section.id}`))]);
    for (const group of settings.settingsGroups) {
      for (const section of group.sections) {
        const spec = router.route(`settings.${section.id}`);
        assert.equal(spec.path, `/settings/${section.id}`);
        assert.equal(spec.hidden === true, !SETTINGS_LEAVES.includes(spec.id), `${spec.id} visibility`);
      }
    }
    const details = new Set(DETAIL_ROUTES.map(item => item.id));
    for (const item of DETAIL_ROUTES) {
      const spec = router.route(item.id);
      assert.equal(spec.hidden, true);
      assert.equal(spec.search, false);
      assert.ok(shell.has(item.opensFrom), `${item.id} opens from ${item.opensFrom}`);
      assert.equal(router.matchRoute(router.pathFor(item.id, item.params)).route.id, item.id);
    }
    const login = new Set(["invite"]);
    assert.equal(router.pathFor("invite", { token: "t" }), "/invite/t");
    const reachable = new Set([...shell, ...palette, ...picker, ...details, ...login]);
    assert.equal(reachable.size, 104);
    assert.deepEqual([...reachable].sort(), router.routes.map(spec => spec.id).sort());
  });

  it("registers Colony and Missions as access-gated non-admin routes", () => {
    for (const [id, capability, path] of [
      ["colony", "colony", "/colony"],
      ["missions", "missions", "/missions"],
      ["missions.detail", "missions", "/missions/:id"],
    ]) {
      const spec = router.route(id);
      assert.equal(spec.path, path);
      assert.equal(spec.capability, capability);
      assert.notEqual(spec.admin, true, `${id} is a server entitlement, not an admin route`);
      assert.equal(spec.area, "me");
      assert.equal(spec.group, "Me");
    }
    assert.equal(router.route("colony").section, "Colony");
    assert.equal(router.route("missions").section, "Missions");
    assert.equal(router.route("missions.detail").section, "Missions");
    assert.equal(router.route("missions.detail").hidden, true);
    assert.equal(router.route("missions.detail").search, false);
    assert.equal(router.matchRoute("/colony")?.route.id, "colony");
    assert.equal(router.matchRoute("/missions")?.route.id, "missions");
    assert.equal(router.matchRoute("/missions/fixture")?.route.id, "missions.detail");
  });

  it("hides Colony and Missions from the default navigation and palette without access", () => {
    for (const options of [{}, { admin: true, access: null }, { admin: true, access: NO_ACCESS },
      { admin: false, access: NO_ACCESS }]) {
      const model = pages.buildNav(options);
      assert.ok(!model.branches.some(branch => branch.label === "Colony"), JSON.stringify(options));
      assert.ok(!model.branches.some(branch => branch.label === "Missions"), JSON.stringify(options));
      const offered = new Set(entryIds(pages.paletteEntries(undefined, options)));
      assert.ok(!offered.has("colony"), JSON.stringify(options));
      assert.ok(!offered.has("missions"), JSON.stringify(options));
      assert.equal(pages.maySee(router.route("colony"), options), false);
      assert.equal(pages.maySee(router.route("missions"), options), false);
    }
  });

  it("shows Colony and Missions after the Hive, under Agents, for a full-access admin", () => {
    const model = pages.buildNav({ admin: true, access: FULL_ACCESS });
    assert.deepEqual(model.branches.map(branch => branch.label), [
      "Planner", "Home Assistant", "Media", "People", "Memory", "Bees", "Hive", "Pets", "Colony", "Missions",
      "Integrations", "Monitoring", "Settings",
    ]);
    assert.deepEqual(branchesOf(model).slice(8, 10), [["Colony", ["colony"]], ["Missions", ["missions"]]]);
    assert.deepEqual(model.branches.slice(5, 10).map(branch => branch.group), ["Agents", "Agents", "Agents", "Agents", "Agents"]);
    const nav = navOnly(renderSidebar({ model }));
    assert.ok(nav.includes('href="#/colony"'), "Colony is a direct link");
    assert.ok(nav.includes('href="#/missions"'), "Missions is a direct link");
    assert.ok(!nav.includes('aria-controls="nav-colony"'), "Colony is a one-leaf branch");
    assert.ok(!nav.includes('aria-controls="nav-missions"'), "Missions is a one-leaf branch");
  });

  it("shows Colony and Missions to a Basic session with mission entitlement", () => {
    const model = pages.buildNav({ admin: false, access: BASIC_ACCESS });
    assert.deepEqual(branchesOf(model), [
      ...BASIC_BRANCHES.slice(0, 5),
      ["Colony", ["colony"]],
      ["Missions", ["missions"]],
      ...BASIC_BRANCHES.slice(5),
    ]);
  });

  it("shows an unlinked admin Colony capacity without Missions", () => {
    const options = { admin: true, access: UNLINKED_ADMIN_ACCESS };
    const model = pages.buildNav(options);
    assert.deepEqual(model.branches.map(branch => branch.label), [
      "Planner", "Home Assistant", "Media", "People", "Memory", "Bees", "Hive", "Pets", "Colony",
      "Integrations", "Monitoring", "Settings",
    ]);
    assert.deepEqual(leavesOf(model).filter(leaf => ["colony", "missions"].includes(leaf.id))
      .map(leaf => leaf.id), ["colony"]);
    const offered = new Set(entryIds(pages.paletteEntries(undefined, options)));
    assert.ok(offered.has("colony"));
    assert.ok(!offered.has("missions"));
  });

  it("matches palette visibility to the access grant and excludes mission detail", () => {
    for (const [options, expected] of [
      [{ admin: true, access: FULL_ACCESS }, ["colony", "missions"]],
      [{ admin: false, access: BASIC_ACCESS }, ["colony", "missions"]],
      [{ admin: true, access: UNLINKED_ADMIN_ACCESS }, ["colony"]],
      [{ admin: true, access: NO_ACCESS }, []],
      [{}, []],
    ]) {
      const offered = new Set(entryIds(pages.paletteEntries(undefined, options)));
      for (const id of ["colony", "missions"]) {
        assert.equal(offered.has(id), expected.includes(id), `${id} with ${JSON.stringify(options)}`);
      }
      assert.ok(!offered.has("missions.detail"), "mission detail stays out of search");
    }
  });

  it("keeps the redirect map untouched", () => {
    const aliases = [
      ["/", "/hive"], ["/calendar", "/today"], ["/reminders", "/planner/reminders"],
      ["/watches", "/planner/watches"], ["/packages", "/planner/packages"],
      ["/me-assistant", "/me/assistant"], ["/profile", "/me/knowledge"],
      ["/activity", "/me/activity"], ["/accounts", "/me/accounts"],
      ["/notifications", "/me/notifications"], ["/traces", "/monitor/turns"],
      ["/turns", "/monitor/turns"], ["/workbench", "/monitor/turns"],
      ["/jobs", "/monitor/queue"], ["/insight", "/monitor/performance"],
      ["/designer", "/hive/bees/home-assistant"], ["/assistant", "/hive/bees/home-assistant/instructions"],
      ["/assistants", "/hive/bees/home-assistant"], ["/assistants/shared", "/hive/bees/home-assistant/instructions"],
      ["/assistants/routing", "/hive/bees/home-assistant/routing"],
      ["/settings/notifications", "/settings/household-alerts"],
      ["/settings/accounts", "/settings/sign-ins"],
      ["/settings/music-assistant", "/settings/music"],
    ];
    for (const [from, to] of aliases) assert.deepEqual(router.resolvePath(from), { path: to, redirect: true });
    assert.deepEqual(router.resolvePath("/turn-7"), { path: "/monitor/turns/7", redirect: true });
    assert.deepEqual(router.resolvePath("/turn-07"), { path: "/turn-07", redirect: false });
    for (const spec of router.routes) assert.equal(router.resolvePath(spec.path).redirect, false, spec.id);
    assert.equal(router.defaultPath, "/hive");
    assert.equal(router.basicDefaultPath, "/home");
  });

  it("keeps the Basic /today fallback, the unknown-route fallback and the session gate", () => {
    assert.equal(router.matchRoute("/not-a-page"), null);
    const routerSource = readFileSync(new URL("../src/lib/router.tsx", import.meta.url), "utf8");
    assert.match(routerSource, /const signedOutState = describe\("\/today"\);/);
    // UP-66: the Hive is the admin landing page; a Basic session that lands there gets Overview.
    assert.match(routerSource, /export const defaultPath = "\/hive";/);
    assert.match(routerSource, /export const basicDefaultPath = "\/home";/);
    assert.match(routerSource, /if \(guarded\) navigate\(guardTarget\(state, admin\)\.path, \{ replace: true \}\);/);
    assert.match(routerSource, /else if \(unknown\) navigate\(landing\(admin\)\.path, \{ replace: true \}\);/);
    const main = readFileSync(new URL("../src/main.tsx", import.meta.url), "utf8");
    // The shell, and with it every page fetch, only mounts after the session resolves.
    assert.ok(main.indexOf("if (loading)") < main.indexOf("<Sidebar"));
    assert.ok(main.indexOf("<Sidebar") < main.indexOf("<RoutedPage"));
    assert.match(main, /if \(inviteToken\) return <InviteSignUp/);
    assert.match(main, /event.key.toLowerCase\(\) === "k"/);
    assert.match(main, /setDrawer\(true\)/);
  });
});

describe("palette", () => {
  it("offers every currently searchable route, including contextual settings sections", () => {
    const entries = pages.paletteEntries();
    const offered = new Set(entryIds(entries));
    const expected = router.routes.filter(spec => spec.search !== false && pages.maySee(spec));
    assert.deepEqual([...offered].sort(), expected.map(spec => spec.id).sort());
    assert.equal(offered.size, 69);
    for (const spec of router.routes) {
      if (spec.id.startsWith("settings.")) assert.ok(offered.has(spec.id), `${spec.id} stays searchable`);
    }
    assert.ok(offered.has("chat"));
    assert.ok(offered.has("settings.models"));
    assert.ok(offered.has("settings.history"));
    assert.ok(!offered.has("colony"));
    assert.ok(!offered.has("missions"));
    for (const spec of router.routes) {
      if (spec.search === false) assert.ok(!offered.has(spec.id), `${spec.id} stays out of search`);
    }
    const fullOptions = { admin: true, access: FULL_ACCESS };
    const full = new Set(entryIds(pages.paletteEntries(undefined, fullOptions)));
    const fullExpected = router.routes.filter(spec =>
      spec.search !== false && pages.maySee(spec, fullOptions));
    assert.deepEqual([...full].sort(), fullExpected.map(spec => spec.id).sort());
    assert.equal(full.size, 71);
    assert.ok(full.has("colony"));
    assert.ok(full.has("missions"));
    assert.ok(!full.has("missions.detail"));
    const overview = entries.find(item => item.id.startsWith("home:"));
    assert.equal(overview.label, "Overview");
    const basic = new Set(entryIds(pages.paletteEntries(undefined, { admin: false })));
    assert.deepEqual([...basic].sort(),
      router.routes.filter(spec => spec.search !== false && pages.maySee(spec, { admin: false }))
        .map(spec => spec.id).sort());
    const basicFullOptions = { admin: false, access: BASIC_ACCESS };
    const basicFull = new Set(entryIds(pages.paletteEntries(undefined, basicFullOptions)));
    assert.deepEqual([...basicFull].sort(),
      router.routes.filter(spec => spec.search !== false && pages.maySee(spec, basicFullOptions))
        .map(spec => spec.id).sort());
    assert.ok(basicFull.has("colony"));
    assert.ok(basicFull.has("missions"));
  });

  it("adds hidden person tabs only while that authorized detail is open", () => {
    const detail = { path: "/people/mila/preferences", area: "people", page: "mila", tab: "preferences",
      params: { key: "mila", tab: "preferences" }, route: router.route("people.person") };
    const open = pages.paletteEntries(detail).filter(item => item.id.startsWith("people.person:"));
    assert.equal(open.length, 9);
    assert.deepEqual(open.map(item => item.to), router.route("people.person").tabs
      .map(tab => `/people/mila/${tab.id}`));
    assert.equal(pages.inPalette(router.route("people.person")), false);
    const closed = { ...detail, path: "/people", params: {}, route: router.route("people") };
    assert.equal(pages.paletteEntries(closed).filter(item => item.id.startsWith("people.person:")).length, 0);
    assert.equal(pages.paletteEntries(detail, { admin: false })
      .filter(item => item.id.startsWith("people.person:")).length, 0);
    const turn = { path: "/monitor/turns/12", area: "monitor", page: "turns", tab: "12",
      params: { turn: "12" }, route: router.route("monitor.turn") };
    assert.equal(pages.inPalette(router.route("monitor.turn")), false);
    assert.equal(pages.paletteEntries(turn).filter(item => item.id.startsWith("monitor.turn:")).length, 0);
  });

  it("uses one visibility predicate for the sidebar and the palette", () => {
    for (const options of [
      {}, { admin: false }, { access: FULL_ACCESS }, { admin: true, access: null },
      { admin: false, access: BASIC_ACCESS }, { admin: true, access: UNLINKED_ADMIN_ACCESS },
      { admin: true, access: NO_ACCESS },
    ]) {
      for (const spec of router.routes) {
        assert.equal(pages.inSidebar(spec, options), pages.maySee(spec, options) && spec.hidden !== true);
        assert.equal(pages.inPalette(spec, options), pages.maySee(spec, options) && spec.search !== false);
        if (pages.inSidebar(spec, options)) assert.equal(pages.inPalette(spec, options), true,
          `${spec.id} cannot be a sidebar leaf without being in the palette`);
      }
    }
    const paletteOnly = router.routes.filter(spec => pages.inPalette(spec) && !pages.inSidebar(spec));
    assert.ok(paletteOnly.length > 0, "search exposes pages the sidebar does not");
    assert.ok(paletteOnly.some(spec => spec.id === "settings.models"));
    for (const spec of paletteOnly) assert.equal(spec.hidden, true);
    assert.ok(pages.paletteEntries().length > leavesOf(pages.buildNav()).length);
  });
});


it("links each contextual breadcrumb to the page that owns it", () => {
  for (const [path, expected] of [
    ["/planner/research/fixture", "/planner/research"],
    ["/people/fixture/preferences", "/people"],
    ["/monitor/turns/12", "/monitor/turns"],
    ["/missions/fixture", "/missions"],
    ["/settings/speech", "/settings"],
  ]) {
    const matched = router.matchRoute(path);
    assert.ok(matched, path);
    const markup = renderToStaticMarkup(createElement(Breadcrumb, { current: { path, ...matched } }));
    assert.deepEqual([...markup.matchAll(/href="#([^"]+)"/g)].map(([, target]) => target), [expected]);
  }
});
