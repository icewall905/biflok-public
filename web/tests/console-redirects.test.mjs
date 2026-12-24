// SOL-18 redirect contract: the exhaustive legacy alias table, canonicalisation, the guards the
// rewrite must not bypass, history, and the drawer's link handling.
//
// Run from `web/`: `node --test tests/console-redirects.test.mjs`. The router is TypeScript + JSX and
// reads `location`, `history` and `window`, so it loads through Vite's SSR loader in middleware mode
// against the synthetic hash-only browser installed below. Dependency discovery is skipped
// (`noDiscovery`) because every module is imported by path, and the dev server is closed in teardown.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { after, before, beforeEach, describe, it } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

const root = fileURLToPath(new URL("..", import.meta.url));

let server;
let router;
let pages;
let Sidebar;
let browser;

/**
 * A minimal hash-only browser. `history` writes fragments only — writing anything else fails the call,
 * which is how the tests notice a document query being replaced — and one `window` object carries the
 * listeners the router registers once, so every test talks to the same listener registry.
 */
function createBrowser({ pathname = "/console", search = "", hash = "" } = {}) {
  const state = { pathname, search, hash };
  let entries = [{ ...state }];
  let index = 0;
  const calls = { push: 0, replace: 0 };
  const listeners = new Map();

  const notify = type => {
    for (const listener of [...(listeners.get(type) ?? [])]) listener({ type });
  };
  const apply = next => Object.assign(state, next);
  const write = (mode, url) => {
    assert.equal(typeof url, "string", "history is written with a URL");
    assert.ok(url.startsWith("#"), `the router writes fragments only, got ${url}`);
    const next = { pathname: state.pathname, search: state.search, hash: url };
    if (mode === "push") {
      entries = entries.slice(0, index + 1);
      entries.push(next);
      index = entries.length - 1;
      calls.push += 1;
    } else {
      entries[index] = next;
      calls.replace += 1;
    }
    apply(next);
  };
  const walk = offset => {
    const target = index + offset;
    if (target < 0 || target >= entries.length) return;
    index = target;
    apply(entries[index]);
    notify("popstate");
    notify("hashchange");
  };

  const location = {};
  for (const key of ["pathname", "search", "hash"]) {
    Object.defineProperty(location, key, { get: () => state[key], enumerable: true });
  }
  Object.assign(globalThis, {
    location,
    history: {
      pushState(_data, _title, url) { write("push", url); },
      replaceState(_data, _title, url) { write("replace", url); },
      back() { walk(-1); },
      forward() { walk(1); },
    },
    window: {
      confirm: () => true,
      addEventListener(type, listener) {
        if (!listeners.has(type)) listeners.set(type, new Set());
        listeners.get(type).add(listener);
      },
      removeEventListener(type, listener) { listeners.get(type)?.delete(listener); },
    },
  });

  return {
    calls,
    get hash() { return state.hash; },
    get search() { return state.search; },
    get pathname() { return state.pathname; },
    get entries() { return entries; },
    get index() { return index; },
    /** A page load: one entry, counters cleared, then the hash listener runs exactly once. */
    load({ hash = "", search = "", pathname = "/console" } = {}) {
      entries = [{ pathname, search, hash }];
      index = 0;
      calls.push = 0;
      calls.replace = 0;
      apply(entries[0]);
      notify("hashchange");
    },
    /** The user edits the address bar: a fresh entry, then the hash listener runs. */
    type(hash) {
      write("push", hash);
      notify("hashchange");
    },
    back() { walk(-1); },
    forward() { walk(1); },
  };
}

before(async () => {
  browser = createBrowser();
  assert.equal(browser.hash, "");
  server = await createServer({
    root,
    configFile: false,
    logLevel: "error",
    appType: "custom",
    server: { middlewareMode: true, ws: false },
    optimizeDeps: { noDiscovery: true, include: [] },
  });
  router = await server.ssrLoadModule("/src/lib/router.tsx");
  pages = await server.ssrLoadModule("/src/shell/pages.tsx");
  ({ Sidebar } = await server.ssrLoadModule("/src/shell/sidebar.tsx"));
  // What the first page load does: `listen` registers the hash/popstate listeners once.
  assert.equal(router.navigate("/home"), true);
});

after(async () => {
  await server.close();
  delete globalThis.location;
  delete globalThis.history;
  delete globalThis.window;
});

beforeEach(() => browser.load({ hash: "#/home" }));

/** SOL-18's alias table, verbatim: every legacy fragment, its canonical fragment and its route. */
const ALIASES = [
  ["/", "/hive", "hive"],
  ["/calendar", "/today", "today"],
  ["/reminders", "/planner/reminders", "planner.reminders"],
  ["/watches", "/planner/watches", "planner.watches"],
  ["/packages", "/planner/packages", "planner.packages"],
  ["/me-assistant", "/me/assistant", "me.assistant"],
  ["/profile", "/me/knowledge", "me.knowledge"],
  ["/activity", "/me/activity", "me.activity"],
  ["/accounts", "/me/accounts", "me.accounts"],
  ["/notifications", "/me/notifications", "me.notifications"],
  ["/traces", "/monitor/turns", "monitor.turns"],
  ["/turns", "/monitor/turns", "monitor.turns"],
  ["/workbench", "/monitor/turns", "monitor.turns"],
  ["/turn-12", "/monitor/turns/12", "monitor.turn"],
  ["/jobs", "/monitor/queue", "monitor.queue"],
  ["/insight", "/monitor/performance", "monitor.performance"],
  ["/designer", "/hive/bees/home-assistant", "assistants"],
  ["/assistant", "/hive/bees/home-assistant/instructions", "assistants.shared"],
  ["/assistants", "/hive/bees/home-assistant", "assistants"],
  ["/assistants/shared", "/hive/bees/home-assistant/instructions", "assistants.shared"],
  ["/assistants/routing", "/hive/bees/home-assistant/routing", "assistants.routing"],
  ["/settings/notifications", "/settings/household-alerts", "settings.household-alerts"],
  ["/settings/accounts", "/settings/sign-ins", "settings.sign-ins"],
  ["/settings/music-assistant", "/settings/music", "settings.music"],
];

const CANONICAL = [
  "/home", "/chat", "/today", "/colony", "/missions", "/missions/fixture",
  "/planner/reminders", "/planner/research", "/planner/research/r-42",
  "/me/assistant", "/me/knowledge", "/me/activity", "/me/accounts", "/me/notifications",
  "/people", "/people/mila/preferences", "/hive/bees/home-assistant",
  "/hive/bees/home-assistant/instructions", "/hive/bees/home-assistant/routing",
  "/monitor/turns", "/monitor/turns/12", "/monitor/queue", "/monitor/performance",
  "/settings", "/settings/sign-ins", "/settings/music", "/settings/household-alerts",
  "/invite/fixture-token",
];

const FULL_ACCESS = { colony: true, missions: true, capacity: true };
const BASIC_ACCESS = { colony: true, missions: true, capacity: false };
const UNLINKED_ADMIN_ACCESS = { colony: true, missions: false, capacity: true };
const NO_ACCESS = { colony: false, missions: false, capacity: false };

describe("SOL-18 legacy aliases", () => {
  for (const [legacy, canonical, id] of ALIASES) {
    it(`${legacy} lands on ${canonical}`, () => {
      assert.deepEqual(router.resolvePath(legacy), { path: canonical, redirect: true });
      assert.deepEqual(router.resolvePath(canonical), { path: canonical, redirect: false });
      assert.equal(router.matchRoute(canonical)?.route.id, id);
      assert.deepEqual(router.resolvePath(router.resolvePath(legacy).path), { path: canonical, redirect: false });

      browser.load({ hash: `#${legacy}` });
      assert.equal(browser.hash, `#${canonical}`, "the displayed hash is canonical");
      assert.deepEqual(browser.calls, { push: 0, replace: 1 }, "canonicalisation replaces the entry");
      assert.equal(browser.entries.length, 1);
      assert.equal(browser.pathname, "/console", "the alias leaves the document path alone");
      assert.equal(browser.search, "", "the alias adds no document query");
    });
  }

  it("offers no alias outside the table", () => {
    for (const path of ["/reminder", "/calendar/events", "/people", "/monitor/turns", "/settings/notification",
      "/turn-5x", "/turn-5/extra", "/turn-5/turns", "/me-assistant/extra", "/foo", "/settings/music",
      "/assistants/other", "/profile/edit"]) {
      assert.deepEqual(router.resolvePath(path), { path, redirect: false }, path);
    }
  });
});

describe("entry points", () => {
  it("lands an empty hash on the Hive (UP-66)", () => {
    browser.load({ hash: "" });
    assert.equal(browser.hash, "#/hive");
    assert.deepEqual(browser.calls, { push: 0, replace: 1 });
  });

  it("keeps the no-hash ?trace= entry at /monitor/turns with its document query", () => {
    browser.load({ search: "?trace=abc123", hash: "" });
    assert.equal(browser.hash, "#/monitor/turns");
    assert.equal(browser.search, "?trace=abc123");
    assert.equal(browser.pathname, "/console");
    assert.deepEqual(browser.calls, { push: 0, replace: 1 });
    assert.equal(router.describe(router.resolvePath(browser.hash).path).route.id, "monitor.turns");
    assert.equal(router.navigate("/monitor/turns"), true);
    assert.deepEqual(browser.calls, { push: 0, replace: 1 }, "the entry adds no history entry");
  });

  it("accepts a hash-prefixed fragment as well as a bare path", () => {
    assert.deepEqual(router.resolvePath("#/calendar"), { path: "/today", redirect: true });
    assert.deepEqual(router.resolvePath("/calendar"), { path: "/today", redirect: true });
    assert.deepEqual(router.resolvePath("#/calendar/"), { path: "/today", redirect: true });
    assert.deepEqual(router.resolvePath("calendar"), { path: "/today", redirect: true });
  });

  it("prefers an existing hash over the trace entry", () => {
    browser.load({ search: "?trace=abc123", hash: "#/today" });
    assert.equal(browser.hash, "#/today");
    assert.equal(browser.search, "?trace=abc123");
    assert.deepEqual(browser.calls, { push: 0, replace: 0 });
  });
});

describe("canonical paths", () => {
  it("leaves an already-canonical path untouched", () => {
    for (const path of CANONICAL) {
      browser.load({ hash: `#${path}` });
      assert.equal(browser.hash, `#${path}`, `${path} keeps its hash`);
      assert.deepEqual(browser.calls, { push: 0, replace: 0 }, `${path} is not rewritten`);
      assert.equal(router.resolvePath(path).redirect, false, path);
      assert.ok(router.matchRoute(path), `${path} matches a route`);
    }
  });
});

describe("dynamic parameters", () => {
  it("encodes people, turn, invite, research and mission parameters once with pathFor", () => {
    assert.equal(router.pathFor("people.person", { key: "mila roe", tab: "preferences" }),
      "/people/mila%20roe/preferences");
    assert.equal(router.pathFor("people.person", { key: "a/b", tab: "profile" }), "/people/a%2Fb/profile");
    assert.equal(router.pathFor("monitor.turn", { turn: "12" }), "/monitor/turns/12");
    assert.equal(router.pathFor("invite", { token: "fixture token" }), "/invite/fixture%20token");
    assert.equal(router.pathFor("planner.research-result", { id: "r 42" }), "/planner/research/r%2042");
    assert.equal(router.pathFor("missions.detail", { id: "m 42/1" }), "/missions/m%2042%2F1");
    assert.deepEqual(router.matchRoute(router.pathFor("people.person", { key: "a b/c", tab: "preferences" })).params,
      { key: "a b/c", tab: "preferences" });
    assert.deepEqual(router.matchRoute(router.pathFor("missions.detail", { id: "m 42/1" })).params,
      { id: "m 42/1" });
  });

  it("decodes a dynamic segment exactly once", () => {
    assert.deepEqual(router.matchRoute("/people/a%252Fb/profile").params, { key: "a%2Fb", tab: "profile" });
    assert.deepEqual(router.matchRoute("/people/mila%20roe/preferences").params, { key: "mila roe", tab: "preferences" });
    assert.deepEqual(router.matchRoute("/monitor/turns/%31%32").params, { turn: "12" });
    assert.deepEqual(router.matchRoute("/invite/fixture%20token").params, { token: "fixture token" });
    assert.deepEqual(router.matchRoute("/planner/research/r%2042").params, { id: "r 42" });
    assert.deepEqual(router.matchRoute("/missions/m%2042%2F1").params, { id: "m 42/1" });
  });

  it("keeps the dynamic path and its fragment query exactly through navigation", () => {
    browser.load({ hash: "#/home" });
    for (const [id, params] of [
      ["people.person", { key: "a b/c", tab: "preferences" }],
      ["monitor.turn", { turn: "12" }],
      ["invite", { token: "fixture token" }],
      ["planner.research-result", { id: "r-42" }],
      ["missions.detail", { id: "m 42/1" }],
    ]) {
      const path = router.pathFor(id, params);
      assert.equal(router.navigate(`${path}?tab=profiles&note=a%20b`), true, id);
      assert.equal(browser.hash, `#${path}?tab=profiles&note=a%20b`, id);
      assert.ok(router.matchRoute(path), `${path} stays a route`);
    }
    assert.equal(browser.search, "", "no document query is written");
  });
});

describe("turn aliases", () => {
  it("maps a positive integer without a leading zero", () => {
    for (const turn of ["1", "12", "1234567890"]) {
      assert.deepEqual(router.resolvePath(`/turn-${turn}`), { path: `/monitor/turns/${turn}`, redirect: true });
      assert.deepEqual(router.describe(`/monitor/turns/${turn}`).params, { turn });
    }
  });

  it("rejects malformed turn aliases", () => {
    for (const legacy of ["/turn-0", "/turn-01", "/turn-007", "/turn-abc", "/turn-", "/turn--1",
      "/turn-1.0", "/turn-1x", "/turn-1/2"]) {
      assert.deepEqual(router.resolvePath(legacy), { path: legacy, redirect: false }, legacy);
      assert.equal(router.matchRoute(legacy), null, legacy);
      const decision = router.routeGuard(router.describe(legacy));
      assert.equal(decision.unknown, true, `${legacy} falls back to the default path`);
      assert.equal(decision.guarded, false, legacy);
      assert.equal(decision.state.route.id, "hive");
      assert.equal(router.routeGuard(router.describe(legacy), { admin: false }).state.route.id, "home",
        `${legacy} falls back to Overview for a Basic session`);
    }
  });

  it("keeps the fragment query when a turn alias resolves", () => {
    browser.load({ hash: "#/today" });
    assert.equal(router.navigate("/turn-7?panel=timing"), true);
    assert.equal(browser.hash, "#/monitor/turns/7?panel=timing");
    assert.equal(browser.calls.push, 1);
  });
});

describe("malformed percent encoding", () => {
  const BROKEN = ["/people/%E0%A4%A/profile", "/people/%/profile", "/people/mila%2/preferences",
    "/monitor/turns/%zz", "/invite/%", "/people/%FF/%FF"];

  it("rejects the match without throwing", () => {
    for (const path of BROKEN) {
      let match;
      assert.doesNotThrow(() => { match = router.matchRoute(path); }, path);
      assert.equal(match, null, path);
      assert.equal(router.describe(path).route, null, path);
    }
  });

  it("sends a broken path to the default fallback instead of a protected target", () => {
    for (const path of BROKEN) {
      const decision = router.routeGuard(router.describe(path), { admin: false });
      assert.equal(decision.unknown, true, path);
      assert.equal(decision.guarded, false, `${path} is rejected, not guarded`);
      assert.equal(decision.state.route.id, "home");
    }
  });

  it("loads a broken hash without throwing and stays stable", () => {
    for (const path of BROKEN) {
      assert.doesNotThrow(() => browser.load({ hash: `#${path}` }), path);
      assert.equal(browser.hash, `#${path}`, "an unknown path is not rewritten");
      assert.doesNotThrow(() => browser.load({ hash: `#${path}` }));
      assert.equal(browser.hash, `#${path}`);
    }
  });
});

describe("stable resolution", () => {
  it("resolves a canonical target to itself and rewrites nothing twice", () => {
    for (const [legacy, canonical] of ALIASES) {
      assert.deepEqual(router.resolvePath(router.resolvePath(legacy).path), { path: canonical, redirect: false }, legacy);
    }
    browser.load({ hash: "#/calendar" });
    assert.deepEqual(browser.calls, { push: 0, replace: 1 });
    assert.equal(router.navigate("/today"), true);
    assert.deepEqual(browser.calls, { push: 0, replace: 1 }, "a second resolution changes nothing");
  });
});

describe("role guard", () => {
  it("still sends a Basic session away after an admin alias resolves", () => {
    for (const legacy of ["/traces", "/turns", "/workbench", "/turn-12", "/designer", "/assistant", "/jobs",
      "/insight", "/settings/notifications", "/settings/accounts", "/settings/music-assistant"]) {
      const path = router.resolvePath(legacy).path;
      const state = router.describe(path);
      assert.equal(state.route.admin, true, `${legacy} resolves to an admin route`);
      const decision = router.routeGuard(state, { admin: false });
      assert.equal(decision.guarded, true, `${legacy} keeps the Basic fallback`);
      assert.equal(decision.unknown, false);
      assert.equal(decision.state.route.id, "today");
      const allowed = router.routeGuard(state);
      assert.equal(allowed.guarded, false);
      assert.equal(allowed.state, state, "an admin keeps the page");
      assert.equal(pages.maySee(state.route, { admin: false }), false, `${legacy} stays unauthorized`);
    }
  });

  it("lets a Basic session keep the aliases that point at its own pages", () => {
    for (const legacy of ["/calendar", "/reminders", "/watches", "/packages", "/me-assistant",
      "/profile", "/activity", "/accounts", "/notifications"]) {
      const path = router.resolvePath(legacy).path;
      const decision = router.routeGuard(router.describe(path), { admin: false });
      assert.equal(decision.guarded, false, legacy);
      assert.equal(decision.unknown, false, legacy);
      assert.equal(decision.state.route.id, router.matchRoute(path).route.id);
    }
  });

  it("sends a Basic session that lands on the Hive to Overview, not Today (UP-66)", () => {
    for (const legacy of ["/", "/hive"]) {
      const decision = router.routeGuard(router.describe(router.resolvePath(legacy).path), { admin: false });
      assert.equal(decision.guarded, true, legacy);
      assert.equal(decision.state.route.id, "home", legacy);
    }
    assert.equal(router.routeGuard(router.describe("/hive/bees"), { admin: false }).state.route.id, "today");
  });

  it("opens an admin's Watches on the Hive's automations filtered to watches, and keeps Basic on Planner", () => {
    assert.equal(router.WATCHES_IN_HIVE, "/hive/automations?kind=watch");
    const planner = readFileSync(new URL("../src/pages/planner/index.tsx", import.meta.url), "utf8");
    assert.match(planner, /if \(admin && current\.page === "watches"\) return <Redirect to=\{WATCHES_IN_HIVE\} \/>;/);
    assert.match(planner, /to: admin \? WATCHES_IN_HIVE : "\/planner\/watches"/);
    const list = readFileSync(new URL("../src/pages/hive/automations/list.tsx", import.meta.url), "utf8");
    assert.match(list, /hashParam\("kind"\)/);
    browser.load({ hash: "#/today" });
    assert.equal(router.navigate(router.WATCHES_IN_HIVE), true);
    assert.equal(browser.hash, "#/hive/automations?kind=watch");
    assert.equal(router.hashParam("kind"), "watch");
  });

  it("never offers an admin page to a Basic drawer", () => {
    const basic = pages.buildNav({ admin: false });
    const targets = [basic.chat, ...basic.branches.flatMap(branch => branch.leaves)].filter(Boolean)
      .map(leaf => leaf.to);
    for (const legacy of ["/traces", "/designer", "/assistant", "/jobs", "/insight", "/settings/notifications"]) {
      assert.ok(!targets.includes(router.resolvePath(legacy).path), `${legacy} stays out of a Basic drawer`);
    }
  });
});

describe("capability guard", () => {
  const CAPABILITY_ROUTES = [
    ["colony", "/colony", "colony"],
    ["missions", "/missions", "missions"],
    ["missions.detail", "/missions/fixture", "missions"],
  ];

  it("keeps a capability route unguarded while /access is unresolved", () => {
    for (const [id, path] of CAPABILITY_ROUTES) {
      const state = router.describe(path);
      assert.equal(state.route.id, id);
      for (const admin of [true, false]) {
        const decision = router.routeGuard(state, { admin, access: null, accessReady: false });
        assert.equal(decision.guarded, false, `${id} survives unresolved access`);
        assert.equal(decision.unknown, false);
        assert.equal(decision.state, state, `${id} keeps its state so a bookmark survives`);
      }
    }
  });

  it("keeps a granted capability route for Basic and admin sessions", () => {
    for (const [id, path, capability] of CAPABILITY_ROUTES) {
      const state = router.describe(path);
      const cases = [
        [{ admin: false, access: BASIC_ACCESS, accessReady: true }, true],
        [{ admin: true, access: UNLINKED_ADMIN_ACCESS, accessReady: true }, capability === "colony"],
        [{ admin: true, access: FULL_ACCESS, accessReady: true }, true],
      ];
      for (const [options, allowed] of cases) {
        const decision = router.routeGuard(state, options);
        assert.equal(decision.guarded, !allowed, `${id} under ${JSON.stringify(options)}`);
        assert.equal(decision.unknown, false);
        if (allowed) assert.equal(decision.state, state);
        else {
          assert.equal(decision.state.route.id, "today");
          assert.equal(decision.state.path, "/today");
        }
      }
    }
  });

  it("guards a denied capability route to /today like the Basic fallback", () => {
    for (const [id, path, capability] of CAPABILITY_ROUTES) {
      const state = router.describe(path);
      const deniedAccess = {
        colony: capability !== "colony",
        missions: capability !== "missions",
        capacity: true,
      };
      for (const admin of [true, false]) {
        for (const access of [NO_ACCESS, deniedAccess]) {
          const decision = router.routeGuard(state, { admin, access, accessReady: true });
          assert.equal(decision.guarded, true, `${id} denied for admin=${admin}`);
          assert.equal(decision.unknown, false);
          assert.equal(decision.state.route.id, "today");
          assert.equal(decision.state.path, "/today");
        }
      }
      // A ready guard with no access fails closed as well.
      const failClosed = router.routeGuard(state);
      assert.equal(failClosed.guarded, true);
      assert.equal(failClosed.unknown, false);
      assert.equal(failClosed.state.route.id, "today");
    }
  });
});

describe("leave guard", () => {
  it("never lets canonicalisation bypass a dirty form", () => {
    browser.load({ hash: "#/chat" });
    const asked = [];
    const remove = router.addLeaveGuard(() => { asked.push("asked"); return false; });
    try {
      assert.equal(router.blocked(), true);
      assert.equal(router.navigate("/today"), false);
      assert.equal(browser.hash, "#/chat");
      assert.deepEqual(browser.calls, { push: 0, replace: 0 });
      browser.type("#/calendar");
      assert.equal(browser.hash, "#/chat", "the alias is refused, not canonicalised");
      assert.equal(router.navigate("/", { replace: true }), false);
      assert.equal(browser.hash, "#/chat");
    } finally {
      remove();
    }
    assert.equal(router.blocked(), false);
    assert.equal(router.navigate("/calendar"), true);
    assert.equal(browser.hash, "#/today");
    assert.ok(asked.length >= 2, "the guard is asked, not skipped");
  });

  it("canonicalises once the form allows leaving", () => {
    browser.load({ hash: "#/chat" });
    const remove = router.addLeaveGuard(() => true);
    try {
      assert.equal(router.navigate("/calendar"), true);
      assert.equal(browser.hash, "#/today");
      assert.equal(browser.calls.push, 1);
    } finally {
      remove();
    }
  });
});

describe("history", () => {
  it("walks backward and forward across canonical entries", () => {
    browser.load({ hash: "#/home" });
    assert.equal(router.navigate("/today"), true);
    assert.equal(router.navigate("/monitor/turns"), true);
    assert.equal(browser.entries.length, 3);
    browser.back();
    assert.equal(browser.hash, "#/today");
    browser.back();
    assert.equal(browser.hash, "#/home");
    browser.forward();
    assert.equal(browser.hash, "#/today");
    assert.equal(browser.entries.length, 3, "walking never grows history");
    assert.equal(browser.calls.push, 2);
  });

  it("canonicalises a legacy entry reached by back or forward in place", () => {
    browser.load({ hash: "#/home" });
    browser.type("#/profile");
    assert.equal(browser.hash, "#/me/knowledge", "a legacy entry canonicalises itself");
    assert.equal(browser.entries.length, 2, "the entry is replaced, not appended");
    browser.back();
    assert.equal(browser.hash, "#/home");
    browser.forward();
    assert.equal(browser.hash, "#/me/knowledge");
    assert.equal(browser.entries.length, 2);
  });
});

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

/** The drawer's <nav> only: the palette trigger and the foot are outside it. */
function navOnly(html) {
  const start = html.indexOf("<nav>");
  const end = html.indexOf("</nav>", start);
  assert.ok(start !== -1 && end > start, "the drawer renders one nav element");
  return html.slice(start, end);
}

function click(link, overrides = {}) {
  const event = {
    defaultPrevented: false,
    button: 0,
    metaKey: false,
    ctrlKey: false,
    shiftKey: false,
    altKey: false,
    preventDefault() { this.defaultPrevented = true; },
    ...overrides,
  };
  link.props.onClick(event);
  return event;
}

describe("mobile drawer", () => {
  it("renders only canonical, known targets", () => {
    const html = navOnly(renderSidebar());
    const hrefs = [...html.matchAll(/href="#([^"]*)"/g)].map(match => match[1]);
    assert.ok(hrefs.length > 0);
    for (const target of hrefs) {
      assert.equal(router.resolvePath(target).redirect, false, `${target} is canonical`);
      assert.ok(router.matchRoute(target), `${target} matches a route`);
    }
    const model = pages.buildNav();
    for (const leaf of [model.chat, ...model.branches.flatMap(branch => branch.leaves)]) {
      assert.equal(router.resolvePath(leaf.to).redirect, false, `${leaf.id} links canonically`);
    }
    const expanded = navOnly(renderSidebar({ model, activeSection: "Monitoring" }));
    assert.match(expanded, /href="#\/monitor\/turns"/, "an expanded branch keeps canonical links");
  });

  it("closes the drawer before navigating, and keeps the fragment query", () => {
    browser.load({ hash: "#/today" });
    const closed = [];
    const link = router.Link({ to: "/calendar?day=2", onClick: () => closed.push("closed"), children: "Calendar" });
    assert.equal(link.props.href, "#/calendar?day=2");
    const event = click(link);
    assert.equal(event.defaultPrevented, true);
    assert.deepEqual(closed, ["closed"], "the drawer closes on the click");
    assert.equal(browser.hash, "#/today?day=2");
    assert.equal(browser.calls.push, 1);
  });

  it("leaves a modified click to the browser but still closes the drawer", () => {
    browser.load({ hash: "#/today" });
    const closed = [];
    const link = router.Link({ to: "/monitor/turns", onClick: () => closed.push("closed"), children: "Turns" });
    const event = click(link, { metaKey: true });
    assert.equal(event.defaultPrevented, false);
    assert.deepEqual(closed, ["closed"]);
    assert.equal(browser.hash, "#/today");
    assert.deepEqual(browser.calls, { push: 0, replace: 0 });
  });

  it("does not push a second entry for the page already open", () => {
    browser.load({ hash: "#/today" });
    const link = router.Link({ to: "/today", onClick() {}, children: "Today" });
    click(link);
    assert.equal(browser.hash, "#/today");
    assert.deepEqual(browser.calls, { push: 0, replace: 0 });
  });
});
