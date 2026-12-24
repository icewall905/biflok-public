// HB-34a: Principles tab. Every fixture is synthetic; requests are mocked through the page
// helpers, so no network runs. JSX modules load through Vite's SSR loader.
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
let server, principles, tabs, api;

before(async () => {
  server = await createServer({ root, configFile: false, logLevel: "error", appType: "custom",
    server: { middlewareMode: true, ws: false }, optimizeDeps: { noDiscovery: true, include: [] } });
  principles = await server.ssrLoadModule("/src/pages/health/principles.tsx");
  tabs = await server.ssrLoadModule("/src/pages/health/tabs.tsx");
  api = await server.ssrLoadModule("/src/lib/api.ts");
});
after(async () => { await server?.close(); });

const rule = (id, text, kind = "do", weight = 1) => ({ id, text, kind, weight });
const builtin = { id: "mediterranean", kind: "builtin", owner_person: null, title: "Mediterranean plate",
  summary: "Olive oil and vegetables", category: "diet", rules: [rule("r1", "Eat vegetables"), rule("r2", "Limit added sugar", "avoid", 2)],
  targets: { protein_g_per_kg: 1.6 }, scoring: null, sources: [{ title: "WHO", url: "https://who.int" }],
  source_document_id: null, seeded_rev: 1, rev: 1, created_at: null, updated_at: null, deleted_at: null };
const custom = { ...builtin, id: "my-pack", kind: "custom", owner_person: "ada", title: "My pack",
  summary: "Mine", category: "sleep", rules: [rule("r9", "Sleep eight hours")], targets: {}, sources: [], rev: 3 };
const activeRow = (principle_id, position, strictness = "firm", note = "") =>
  ({ person_key: "ada", principle_id, position, strictness, note });
describe("Principles tab: data, validation and API helpers", () => {
  it("loads principles and documents, sorts and validates the active set and builds the payload", async () => {
    const calls = [], errors = [];
    const loaded = await principles.loadPrinciplesTabData(async path => {
      calls.push(path);
      if (path.includes("/documents")) return [{ id: 7, title: "Guide", status: "indexed" }];
      return { library: [builtin], active: [activeRow("mediterranean", 1, "guide", " daily ")] };
    }, "mila", error => errors.push(error));
    deep(calls.sort(), ["/health/documents?person=mila", "/health/principles?person=mila"]);
    eq(loaded.principles.library[0].id, "mediterranean"); eq(loaded.documents[0].id, 7); deep(errors, []);
    const active = principles.activeFromServer([
      activeRow("b", 2), activeRow("a", 0, "guide", " keep "),
    ]);
    deep(active, [{ principle_id: "a", strictness: "guide", note: " keep " }, { principle_id: "b", strictness: "firm", note: "" }]);
    deep(principles.activePayload(active), [
      { principle_id: "a", position: 0, strictness: "guide", note: "keep" },
      { principle_id: "b", position: 1, strictness: "firm", note: "" },
    ]);
    eq(principles.validateActiveDraft(active), "");
    const six = Array.from({ length: 6 }, (_, index) => ({ principle_id: `p${index}`, strictness: "firm", note: "" }));
    eq(principles.validateActiveDraft([...six, { principle_id: "p7", strictness: "firm", note: "" }]), "At most 6 active principles.");
    assert.match(principles.validateActiveDraft([...active, active[0]]), /only once/);
    assert.match(principles.validateActiveDraft([{ ...active[0], note: "x".repeat(301) }]), /300/);
    assert.match(principles.validateActiveDraft([{ ...active[0], strictness: "hard" }]), /firm or guide/);
    deep(principles.moveActive(six, 0, 1).map(item => item.principle_id).slice(0, 2), ["p1", "p0"]);
    deep(principles.moveActive(six, 0, -1).map(item => item.principle_id), six.map(item => item.principle_id));
    eq(principles.activeDirty(six, six), false);
    eq(principles.activeDirty(six, principles.moveActive(six, 0, 1)), true);

    const authErrors = [];
    const failed = await principles.loadPrinciplesTabData(async path => {
      if (path.includes("/documents")) throw new api.APIError(401, "Sign in to continue");
      return { library: [], active: [] };
    }, "", error => authErrors.push(error));
    eq(failed.principles.library.length, 0); deep(failed.documents, []);
    assert.match(failed.documentsProblem, /Sign in to continue/);
    eq(authErrors.length, 1); eq(authErrors[0].status, 401);
  });

  it("saves the active set, duplicates, deletes and drafts without creating a principle", async () => {
    const calls = [];
    const req = (path, body, method) => {
      calls.push({ path, body, method });
      if (method === "DELETE") return Promise.resolve({ deleted: "my-pack" });
      if (path.includes("/duplicate")) return Promise.resolve({ ...custom, id: "copy", title: "Copy of Mediterranean plate" });
      if (path.includes("draft-from-document")) return Promise.resolve({ title: "Draft", summary: "Drafted",
        category: "diet", rules: [rule("r1", "From doc")], targets: { fiber_g_min: 30 }, sources: [] });
      return Promise.resolve([activeRow("mediterranean", 0)]);
    };
    const saved = await principles.saveActivePrinciples(req, "mila", [{ principle_id: "mediterranean", strictness: "firm", note: " keep " }]);
    eq(saved[0].principle_id, "mediterranean");
    deep(calls[0], { path: "/health/principles/active?person=mila", body: [{ principle_id: "mediterranean", position: 0, strictness: "firm", note: "keep" }], method: "PUT" });
    const emptyCalls = [];
    await principles.saveActivePrinciples(async (path, body, method) => { emptyCalls.push([path, body, method]); return []; }, "", []);
    deep(emptyCalls, [["/health/principles/active", [], "PUT"]]);
    let localCalled = false;
    await assert.rejects(() => principles.saveActivePrinciples(async () => { localCalled = true; return []; }, "",
      Array.from({ length: 7 }, () => ({ principle_id: "p", strictness: "firm", note: "" }))),
      error => error.status === 422 && /At most 6/.test(error.message));
    eq(localCalled, false);

    const duplicated = await principles.duplicatePrinciple(req, "mila", "mediterranean");
    eq(duplicated.id, "copy");
    eq((await principles.deletePrinciple(req, "mila", "my-pack")).deleted, "my-pack");
    const draft = await principles.draftPrincipleFromDocument(req, "mila", 7);
    eq(draft.title, "Draft");
    deep(calls.map(call => [call.path, call.method]), [
      ["/health/principles/active?person=mila", "PUT"],
      ["/health/principles/mediterranean/duplicate?person=mila", "POST"],
      ["/health/principles/my-pack?person=mila", "DELETE"],
      ["/health/principles/draft-from-document?person=mila", "POST"],
    ]);
    deep(calls[3].body, { document_id: 7 });
    ok(!calls.some(call => call.path.startsWith("/health/principles?") && call.method === "POST"));
  });

  it("validates principle forms, maps 422s and merges 409 conflicts keeping edits", async () => {
    const form = { title: "  My pack  ", summary: " Keep ", category: "sleep",
      rules: [rule("r1", " Sleep ", "do", 2)], targets: [{ key: " fiber_g_min ", value: 30 }],
      sources: [{ title: " WHO ", url: " https://who.int ", document_id: 7 }] };
    const checked = principles.validatePrincipleForm(form);
    deep(checked.errors, {});
    deep(checked.body, { title: "My pack", summary: "Keep", category: "sleep", rules: [rule("r1", "Sleep", "do", 2)],
      targets: { fiber_g_min: 30 }, sources: [{ title: "WHO", url: "https://who.int", document_id: 7 }] });
    assert.match(principles.validatePrincipleForm({ ...form, title: " " }).errors.title, /required/);
    assert.match(principles.validatePrincipleForm({ ...form, title: "x".repeat(81) }).errors.title, /80/);
    assert.match(principles.validatePrincipleForm({ ...form, summary: "x".repeat(401) }).errors.summary, /400/);
    assert.match(principles.validatePrincipleForm({ ...form, rules: Array.from({ length: 31 }, (_, i) => rule(`r${i}`, "t")) }).errors.rules, /30/);
    assert.match(principles.validatePrincipleForm({ ...form, rules: [rule("r1", "t", "do", 4)] }).errors.rules, /weight/);
    assert.match(principles.validatePrincipleForm({ ...form, rules: [rule("r1", " ")] }).errors.rules, /Rule 1 needs text/);
    assert.match(principles.validatePrincipleForm({ ...form, targets: [{ key: "x", value: Number.NaN }] }).errors.targets, /finite/);
    assert.match(principles.validatePrincipleForm({ ...form, targets: [{ key: "", value: 1 }] }).errors.targets, /key/);
    assert.match(principles.validatePrincipleForm({ ...form, sources: [{ title: "", url: "", document_id: null }] }).errors.sources, /title/);
    eq(principles.nextRuleId([rule("rule-1", "a"), rule("rule-2", "b")]), "rule-3");
    eq(principles.nextRuleId([rule("rule-2", "a")]), "rule-3");
    deep(principles.mapPrincipleProblem(new api.APIError(422, "valid", undefined, [{ loc: ["body", "sources", 0, "title"], msg: "bad source" }])),
      { sources: "bad source" });
    deep(principles.mapPrincipleProblem(new api.APIError(422, "Target values must be finite numbers.")),
      { targets: "Target values must be finite numbers." });
    deep(principles.mapPrincipleProblem(new api.APIError(422, "That principle contains a secret-looking string; remove it.")),
      { general: "That principle contains a secret-looking string; remove it." });

    const calls = [];
    const req = (path, body, method) => {
      calls.push({ path, body, method });
      if (method === "POST") return Promise.resolve(custom);
      if (method === "PUT") return Promise.reject(new api.APIError(409, "This principle changed since you loaded it"));
      return Promise.resolve({ library: [{ ...custom, rev: 5, title: "Their title", summary: "Their summary",
        category: "gut", rules: [rule("r5", "Their rule")], targets: { protein_g_per_kg: 2 },
        sources: [{ title: "Their source", url: null, document_id: null }] }], active: [] });
    };
    const created = await principles.savePrincipleDraft({ request: req, person: "mila",
      editing: { mode: "create", baseline: principles.emptyPrincipleForm() }, form });
    ok(created.ok); eq(created.principle.id, "my-pack");
    deep(calls[0], { path: "/health/principles?person=mila", body: checked.body, method: "POST" });
    const baseline = { ...form, title: "Old", targets: [{ key: "fiber_g_min", value: 20 }] };
    const draft = { ...form, title: "Mine", targets: [{ key: "fiber_g_min", value: 40 }] };
    const conflict = await principles.savePrincipleDraft({ request: req, person: "mila",
      editing: { mode: "edit", id: "my-pack", rev: 3, baseline }, form: draft });
    ok(!conflict.ok); eq(conflict.conflict, true); eq(conflict.rev, 5);
    assert.match(conflict.message, /Changed elsewhere/);
    deep(calls[1].path, "/health/principles/my-pack?person=mila"); eq(calls[1].method, "PUT"); eq(calls[1].body.rev, 3);
    deep(calls[2], { path: "/health/principles?person=mila", body: undefined, method: undefined });
    deep([conflict.draft.title, conflict.draft.summary, conflict.draft.category, conflict.draft.rules[0].id, conflict.draft.targets[0].value],
      ["Mine", "Their summary", "gut", "r5", 40]);
    eq(conflict.baseline.summary, "Their summary");

    const mapped = await principles.savePrincipleDraft({ request: () => Promise.reject(new api.APIError(422, "Target values must be finite numbers.")),
      person: "", editing: { mode: "create", baseline: principles.emptyPrincipleForm() }, form });
    ok(!mapped.ok); assert.match(mapped.errors.targets, /finite/);
  });

  it("renders the active set, read-only built-ins, custom actions, the editor and the draft picker", () => {
    const active = [{ principle_id: "mediterranean", strictness: "guide", note: "With lunch" },
      { principle_id: "my-pack", strictness: "firm", note: "" }];
    const props = { library: [builtin, custom], active, baseline: active, documentId: "7",
      documents: [{ id: 7, title: "Guide", status: "indexed" }], myDataHref: "/health/data?person=mila" };
    const html = renderToStaticMarkup(createElement(principles.PrinciplesView, props));
    ok(html.indexOf("Mediterranean plate") < html.indexOf("My pack"));
    assert.match(html, /Strictness for Mediterranean plate/);
    assert.match(html, /<option value="guide" selected="">Guide<\/option>/);
    assert.match(html, /Personal note for Mediterranean plate/);
    assert.match(html, /aria-label="Move Mediterranean plate up"[^>]*disabled=""/);
    assert.match(html, /aria-label="Move my-pack up"|aria-label="Move My pack up"/);
    assert.match(html, /aria-label="Move My pack down"[^>]*disabled=""/);
    assert.match(html, /Built-in · read-only/);
    assert.match(html, /2 rules/);
    assert.match(html, /Sources: WHO/);
    assert.doesNotMatch(html, /aria-label="Edit Mediterranean plate"/);
    assert.doesNotMatch(html, /aria-label="Delete Mediterranean plate"/);
    assert.match(html, /aria-label="Edit My pack"/);
    assert.match(html, /aria-label="Delete My pack"/);
    assert.match(html, /aria-label="Duplicate Mediterranean plate"/);
    assert.match(html, /Draft from document/);
    assert.match(html, /<option value="7" selected="">Guide \(indexed\)<\/option>/);

    const editing = renderToStaticMarkup(createElement(principles.PrinciplesView, { ...props,
      editor: { mode: "create", baseline: principles.emptyPrincipleForm(), draftTitle: "Guide",
        form: { ...principles.emptyPrincipleForm(), title: "Draft", rules: [rule("r1", "Rule", "do", 2)],
          targets: [{ key: "protein_g_per_kg", value: 1.6 }], sources: [{ title: "WHO", url: "https://who.int", document_id: 7 }] } },
      editorErrors: { title: "Title is required." }, editorNotice: "Changed elsewhere." }));
    assert.match(editing, /Draft from Guide/);
    assert.match(editing, /role="alert"[^>]*>Title is required\./);
    assert.match(editing, /Changed elsewhere\./);
    for (const label of ["Rule 1 text", "Rule 1 kind", "Rule 1 weight", "Target 1 key", "Target 1 value", "Source 1 title", "Source 1 URL"])
      assert.match(editing, new RegExp(`aria-label="${label}"`));
    const emptyDocs = renderToStaticMarkup(createElement(principles.PrinciplesView, { ...props, documents: [] }));
    assert.match(emptyDocs, /No documents yet\./); assert.match(emptyDocs, /href="#\/health\/data\?person=mila"/);
    assert.match(renderToStaticMarkup(createElement(principles.PrinciplesView, { ...props, loaded: false, loading: true })), /Loading principles/);
    assert.match(renderToStaticMarkup(createElement(principles.PrinciplesView, { ...props, loaded: false, problem: "Down (trace 3)" })),
      /Could not load principles: Down \(trace 3\)/);
    const empty = renderToStaticMarkup(createElement(principles.PrinciplesView, { ...props, library: [], active: [], baseline: [] }));
    assert.match(empty, /No active principles/); assert.match(empty, /No principles in the library/);
  });
});
