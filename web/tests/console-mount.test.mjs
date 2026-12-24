// SW-D16 mounting wiring: the Colony and Missions route wrappers and how the shell gates
// and renders them. JSX modules load through Vite's SSR loader in middleware mode, the same
// idiom as console-navigation.test.mjs; every fixture is synthetic.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { after, before, beforeEach, describe, it } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

const root = fileURLToPath(new URL("..", import.meta.url));
const MISSION_ID = "11111111-1111-4111-8111-111111111111";

let server;
let colonyRoute;
let missionsPage;
let missionsDetail;
let poll;

before(async () => {
  server = await createServer({
    root,
    configFile: false,
    logLevel: "error",
    appType: "custom",
    server: { middlewareMode: true, ws: false },
    optimizeDeps: { noDiscovery: true, include: [] },
  });
  colonyRoute = await server.ssrLoadModule("/src/pages/colony/route.tsx");
  missionsPage = await server.ssrLoadModule("/src/pages/missions/index.tsx");
  missionsDetail = await server.ssrLoadModule("/src/pages/missions/detail.tsx");
  poll = await server.ssrLoadModule("/src/lib/use-colony-poll.ts");
});

after(async () => {
  await server.close();
});

beforeEach(() => {
  poll.resetColonyAccess();
});

function recorder() {
  const calls = [];
  const request = (path, body, method) => {
    calls.push({ path, body, method });
    return Promise.resolve({});
  };
  return { calls, request };
}

describe("mounted route wrappers", () => {
  it("renders the colony route in its access placeholder with no drawer or request", () => {
    const { calls, request } = recorder();
    const markup = renderToStaticMarkup(createElement(colonyRoute.ColonyRoute, {
      request, errors: () => {},
    }));
    assert.match(markup, /<h1>Colony<\/h1>/);
    assert.match(markup, /Checking whether this session can read colony data/);
    assert.doesNotMatch(markup, /colony-slot-details|role="dialog"|Assignment details/);
    assert.deepEqual(calls, []);
  });

  it("mounts the granted colony page without a drawer on its initial render", async () => {
    await poll.loadColonyAccess(async () => ({ colony: true, missions: true, capacity: false }));
    const { calls, request } = recorder();
    const markup = renderToStaticMarkup(createElement(colonyRoute.ColonyRoute, {
      request, errors: () => {},
    }));
    assert.match(markup, /<h1>Colony<\/h1>/);
    assert.match(markup, /Loading colony data/);
    assert.doesNotMatch(markup, /colony-slot-details|role="dialog"|Assignment details/);
    assert.deepEqual(calls, []);
  });

  it("keeps the colony drawer state inside the route and keys it by mission and assignment", () => {
    const source = readFileSync(new URL("../src/pages/colony/route.tsx", import.meta.url), "utf8");
    assert.match(source, /useState<Slot \| null>\(null\)/);
    assert.match(source, /onOpenSlot=\{setSlot\}/);
    assert.match(source, /<SlotDetails key=\{slot\.mission_id \+ ":" \+ slot\.assignment_id\}/);
    assert.match(source, /onClose=\{\(\) => setSlot\(null\)\}/);
  });

  it("renders the missions list and detail wrappers without fetching on SSR", () => {
    for (const [component, props, title] of [
      [missionsPage.MissionsPage, {}, "Missions"],
      [missionsDetail.MissionDetailPage, { id: MISSION_ID }, "Mission detail"],
    ]) {
      const { calls, request } = recorder();
      const markup = renderToStaticMarkup(createElement(component, {
        request, errors: () => {}, ...props,
      }));
      assert.match(markup, new RegExp(`<h1>${title}</h1>`));
      assert.match(markup, /Loading colony data/);
      assert.deepEqual(calls, []);
    }
  });
});

describe("shell mounting", () => {
  const main = readFileSync(new URL("../src/main.tsx", import.meta.url), "utf8");

  it("imports and mounts Colony, Missions and Mission detail with controls", () => {
    assert.match(main, /import \{ ColonyRoute \} from "\.\/pages\/colony\/route"/);
    assert.match(main, /import \{ MissionsPage \} from "\.\/pages\/missions\/index"/);
    assert.match(main, /import \{ MissionDetailPage \} from "\.\/pages\/missions\/detail"/);
    assert.match(main, /import \{ MissionControls \} from "\.\/pages\/missions\/controls"/);
    assert.match(main, /case "colony": return <ColonyRoute request=\{api\} errors=\{errors\} \/>/);
    assert.match(main, /case "missions": return <MissionsPage request=\{api\} errors=\{errors\} \/>/);
    assert.match(main, /case "missions\.detail": return <MissionDetailPage request=\{api\} errors=\{errors\} id=\{current\.params\.id\}/);
    assert.match(main, /renderControls=\{\(detail, refresh\) => <MissionControls request=\{api\} errors=\{errors\} detail=\{detail\}\s+onRefresh=\{refresh\} \/>\}/);
  });

  it("gates capability routes on resolved access before mounting a protected page", () => {
    assert.match(main, /const accessState = useColonyAccess\(api, user !== undefined\)/);
    assert.match(main, /state\.status === "ready" \|\| state\.status === "unauthorized"/);
    assert.match(main, /useRoute\(\{\s*admin: !viewer, access: accessState\.access, accessReady: accessResolved\(accessState\),\s*\}\)/);
    assert.match(main, /buildNav\(\{ admin: !viewer, access: accessState\.access, bees \}\)/);
    assert.match(main, /paletteEntries\(current, \{ admin: !viewer, access: accessState\.access, bees \}\)/);
    assert.match(main, /if \(!accessResolved\(access\)\) return <CheckingAccess current=\{current\} \/>/);
    assert.match(main, /if \(access\.access\?\.\[capability\] !== true\) return <AccessUnavailable current=\{current\} \/>/);
    const gate = main.indexOf("if (capability)");
    const dispatch = main.indexOf("switch (current.route?.id)");
    const colonyCase = main.indexOf('case "colony"');
    assert.ok(gate !== -1 && gate < dispatch && dispatch < colonyCase,
      "the capability gate runs before the page switch");
  });
});
