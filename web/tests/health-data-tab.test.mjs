// HB-34: My data tab with Facts, Goals, Documents and Entries. Every fixture is synthetic;
// requests and multipart uploads are mocked through the page helpers, so no network runs.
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
let server, principles, data, tabs, api;

before(async () => {
  server = await createServer({ root, configFile: false, logLevel: "error", appType: "custom",
    server: { middlewareMode: true, ws: false }, optimizeDeps: { noDiscovery: true, include: [] } });
  principles = await server.ssrLoadModule("/src/pages/health/principles.tsx");
  data = await server.ssrLoadModule("/src/pages/health/data.tsx");
  tabs = await server.ssrLoadModule("/src/pages/health/tabs.tsx");
  api = await server.ssrLoadModule("/src/lib/api.ts");
});
after(async () => { await server?.close(); });

const factBase = { id: 1, person_key: "ada", kind: "allergy", title: "Peanuts", detail: "Avoid",
  value_num: 3, unit: "mm", observed_on: "2026-12-01", valid_until: "2027-01-01", severity: "high",
  visibility: "private", source: "user", confirmed_at: "2026-12-01T10:00:00Z", version: 2,
  created_at: null, updated_at: null, deleted_at: null };
const proposalFact = { ...factBase, id: 2, kind: "note", title: "Uses supplement", detail: "",
  value_num: null, unit: null, observed_on: null, valid_until: null, severity: null, source: "hale",
  confirmed_at: null, visibility: "partner", version: 1 };
const partnerFact = { ...factBase, id: 3, person_key: "mila", kind: "lab_result", title: "Vitamin D",
  detail: "Low", value_num: 25, unit: "nmol/L", observed_on: "2026-11-20", valid_until: null,
  severity: null, visibility: "partner", source: "user", confirmed_at: "2026-11-20T10:00:00Z" };
const goalBase = { id: 9, person_key: "ada", metric: "weight_kg", title: "Reach 60", start_value: 70,
  target_value: 60, start_on: "2026-01-01", target_on: "2026-03-01", status: "active", version: 4,
  created_at: null, updated_at: null };
const goalEntry = { ...goalBase, current_value: 67.5, progress_pct: 25 };
const ownDoc = { id: 11, person_key: "ada", title: "Guide", mime: "text/markdown", bytes: 2048,
  visibility: "private", status: "indexed", error: null, chunk_count: 3, source: "upload",
  created_at: "2026-12-20T10:00:00Z", updated_at: null, deleted_at: null };
const sharedDoc = { ...ownDoc, id: 14, title: "Partner plan", person_key: "mila", visibility: "partner" };
const householdDoc = { ...ownDoc, id: 15, title: "Household", person_key: null, visibility: "household" };
const jsonResponse = (body, status = 200) => new Response(JSON.stringify(body),
  { status, headers: { "Content-Type": "application/json" } });

describe("My data tab: facts, goals, documents, entries", () => {
  it("loads facts, goals, documents and the owner key per person scope and forwards 401", async () => {
    const calls = [];
    const okLoad = await data.loadHealthDataTabData(async path => {
      calls.push(path);
      if (path === "/me") return { person_key: "ada" };
      if (path.includes("/facts")) return [factBase, partnerFact];
      if (path.includes("/goals")) return [goalEntry];
      if (path.includes("/documents")) return [ownDoc];
      return [];
    }, "");
    deep(calls.sort(), ["/health/documents", "/health/facts", "/health/goals", "/me"]);
    eq(okLoad.personKey, "ada"); eq(okLoad.facts.length, 2); eq(okLoad.goals[0].id, 9); eq(okLoad.documents[0].id, 11);
    deep([okLoad.factsProblem, okLoad.goalsProblem, okLoad.documentsProblem], ["", "", ""]);
    const adminCalls = [];
    await data.loadHealthDataTabData(async path => { adminCalls.push(path); return []; }, "mila");
    deep(adminCalls.sort(), ["/health/documents?person=mila", "/health/facts?person=mila", "/health/goals?person=mila"]);
    const auth = [];
    const partial = await data.loadHealthDataTabData(async path => {
      if (path === "/me") throw new api.APIError(401, "Sign in");
      if (path.includes("/goals")) throw new api.APIError(409, "This row changed since you loaded it", 4);
      if (path.includes("/documents")) throw new api.APIError(500, "Docs down");
      return [factBase];
    }, "", error => auth.push(error));
    eq(partial.facts.length, 1); deep(partial.goals, []); deep(partial.documents, []);
    assert.match(partial.goalsProblem, /Changed elsewhere.*trace 4/);
    eq(partial.documentsProblem, "Docs down"); eq(auth.length, 1); eq(auth[0].status, 401);
    assert.match(data.dataProblemText(new api.APIError(403, "Shared facts are read-only for the partner")), /read-only/);
    eq(data.dataProblemText(new api.APIError(409, "Connect HealthHub under Accounts first.")), "Connect HealthHub under Accounts first.");
  });

  it("renders grouped facts with Hale proposals, partner read-only rows, severity and lab values", () => {
    const html = renderToStaticMarkup(createElement(data.FactGroups, {
      facts: [factBase, proposalFact, partnerFact, { ...proposalFact, id: 4, title: "Confirmed proposal", confirmed_at: "2026-12-21T09:00:00Z" }],
      personKey: "ada", onEdit: noop, onConfirm: noop, onDelete: noop,
    }));
    ok(html.indexOf("Peanuts") < html.indexOf("Vitamin D"));
    ok(html.indexOf("Vitamin D") < html.indexOf("Uses supplement"));
    assert.match(html, /Peanuts/); assert.match(html, /Severity: high/); assert.match(html, /3 mm/);
    assert.match(html, /observed 1 Dec 2026/); assert.match(html, /until 1 Jan 2027/);
    assert.match(html, /Private/); assert.match(html, /aria-label="Edit Peanuts"/); assert.match(html, /aria-label="Delete Peanuts"/);
    assert.doesNotMatch(html, /aria-label="Confirm Peanuts"/);
    assert.match(html, /Hale proposal · needs confirmation/);
    assert.match(html, /aria-label="Confirm Uses supplement"/);
    assert.match(html, /Hale proposal · confirmed/);
    assert.match(html, /Vitamin D/); assert.match(html, /Shared by partner · read-only/);
    assert.match(html, /25 nmol\/L/); assert.match(html, /observed 20 Nov 2026/);
    assert.doesNotMatch(html, /aria-label="Edit Vitamin D"/);
    assert.doesNotMatch(html, /aria-label="Delete Vitamin D"/);
    assert.doesNotMatch(html, /aria-label="Confirm Vitamin D"/);
    assert.match(renderToStaticMarkup(createElement(data.FactGroups, { facts: [], personKey: "ada" })), /No facts yet/);
  });

  it("validates facts, maps 422s and merges 409 conflicts preserving edits", async () => {
    const form = { kind: "lab_result", title: " Vitamin D ", detail: "Low", value_num: 25, unit: " nmol/L ",
      observed_on: "2026-11-20", valid_until: "2027-02-20", severity: "", visibility: "partner" };
    const checked = data.validateFactForm(form);
    deep(checked.errors, {});
    deep(checked.body, { kind: "lab_result", title: "Vitamin D", detail: "Low", value_num: 25, unit: "nmol/L",
      observed_on: "2026-11-20", valid_until: "2027-02-20", severity: null, visibility: "partner" });
    assert.match(data.validateFactForm({ ...form, title: " " }).errors.title, /required/);
    assert.match(data.validateFactForm({ ...form, value_num: Number.NaN }).errors.value_num, /finite/);
    assert.match(data.validateFactForm({ ...form, observed_on: "2026-02-30" }).errors.observed_on, /valid date/);
    assert.match(data.validateFactForm({ ...form, valid_until: "2026-01-01" }).errors.valid_until, /on or after/);
    assert.match(data.validateFactForm({ ...form, severity: "extreme" }).errors.severity, /severity/);
    assert.match(data.validateFactForm({ ...form, visibility: "shared" }).errors.visibility, /visibility/);
    deep(data.mapFactProblem(new api.APIError(422, "x", undefined, [{ loc: ["body", "valid_until"], msg: "bad date" }])), { valid_until: "bad date" });
    deep(data.mapFactProblem(new api.APIError(422, "That fact contains a secret-looking string; remove it.")),
      { general: "That fact contains a secret-looking string; remove it." });
    deep(data.mapFactProblem(new api.APIError(422, "valid_until must be on or after observed_on.")),
      { valid_until: "valid_until must be on or after observed_on." });

    const baseline = { ...form, title: "Old", value_num: 1 };
    const draft = { ...form, title: "Mine", value_num: 30 };
    const latest = { ...factBase, id: 5, version: 7, title: "Theirs", detail: "Latest", value_num: 99,
      unit: "ug", observed_on: "2026-01-01", valid_until: null, severity: "low", visibility: "private" };
    const merged = data.mergeFactConflict(baseline, draft, latest);
    deep([merged.draft.title, merged.draft.value_num, merged.draft.detail, merged.draft.unit, merged.draft.severity, merged.version],
      ["Mine", 30, "Latest", "ug", "low", 7]);
    const calls = [];
    const req = (path, body, method) => {
      calls.push({ path, body, method });
      if (method === "POST") return Promise.resolve(factBase);
      if (method === "PUT") return Promise.reject(new api.APIError(409, "This row changed since you loaded it"));
      return Promise.resolve([latest]);
    };
    const created = await data.saveFactDraft({ request: req, person: "mila",
      editing: { mode: "create", baseline: data.emptyFactForm() }, form });
    ok(created.ok); deep(calls[0], { path: "/health/facts?person=mila", body: checked.body, method: "POST" });
    const conflict = await data.saveFactDraft({ request: req, person: "mila",
      editing: { mode: "edit", id: 5, version: 6, baseline }, form: draft });
    ok(!conflict.ok); eq(conflict.conflict, true); eq(conflict.version, 7);
    assert.match(conflict.message, /Changed elsewhere/);
    deep([conflict.draft.title, conflict.draft.value_num, conflict.draft.detail], ["Mine", 30, "Latest"]);
    deep(calls.slice(1).map(call => [call.path, call.method]),
      [["/health/facts/5?person=mila", "PUT"], ["/health/facts?person=mila", undefined]]);
    eq(calls[1].body.version, 6); ok(!("kind" in calls[1].body));

    const helperCalls = [];
    const helperReq = async (path, body, method) => {
      helperCalls.push([path, body, method]);
      return method === "POST" ? { ...factBase, confirmed_at: "2026-12-22T10:00:00Z" } : { deleted: 1 };
    };
    ok((await data.confirmFact(helperReq, "mila", 1)).confirmed_at);
    eq((await data.deleteFact(helperReq, "mila", 1)).deleted, 1);
    deep(helperCalls, [["/health/facts/1/confirm?person=mila", undefined, "POST"], ["/health/facts/1?person=mila", undefined, "DELETE"]]);
  });

  it("validates goals, renders server progress and saves with 409 merge", async () => {
    const form = { metric: "weight_kg", title: " Reach 60 ", start_value: 70, target_value: 60,
      start_on: "2026-01-01", target_on: "2026-03-01", status: "active" };
    const checked = data.validateGoalForm(form);
    deep(checked.errors, {});
    deep(checked.create, { metric: "weight_kg", title: "Reach 60", start_value: 70, target_value: 60, start_on: "2026-01-01", target_on: "2026-03-01" });
    deep(checked.update, { title: "Reach 60", start_value: 70, target_value: 60, start_on: "2026-01-01", target_on: "2026-03-01", status: "active" });
    assert.match(data.validateGoalForm({ ...form, title: " " }).errors.title, /required/);
    assert.match(data.validateGoalForm({ ...form, target_on: "2025-12-31" }).errors.target_on, /on or after/);
    assert.match(data.validateGoalForm({ ...form, start_on: "2026-02-30" }).errors.start_on, /valid date/);
    assert.match(data.validateGoalForm({ ...form, target_value: Number.NaN }).errors.target_value, /finite/);
    assert.match(data.validateGoalForm({ ...form, status: "paused" }).errors.status, /active, met or dropped/);
    deep(data.mapGoalProblem(new api.APIError(422, "Goal values must be finite numbers.")),
      { start_value: "Goal values must be finite numbers.", target_value: "Goal values must be finite numbers." });
    deep(data.mapGoalProblem(new api.APIError(422, "target_on must be on or after start_on.")),
      { target_on: "target_on must be on or after start_on." });
    deep(data.mapGoalProblem(new api.APIError(422, "That goal contains a secret-looking string; remove it.")),
      { general: "That goal contains a secret-looking string; remove it." });

    const html = renderToStaticMarkup(createElement(data.GoalList, { goals: [goalEntry,
      { ...goalEntry, id: 10, title: "Met goal", status: "met", current_value: 60, progress_pct: 100 }], onEdit: noop, onDelete: noop }));
    assert.match(html, /Reach 60/); assert.match(html, /In progress/); assert.match(html, /25%/);
    assert.match(html, /current 67,5 kg · target 60 kg · Decreasing/);
    assert.match(html, /Start 1 Jan 2026 → target date 1 Mar 2026/);
    assert.match(html, /aria-label="Edit Reach 60"/); assert.match(html, /aria-label="Delete Reach 60"/);
    assert.match(html, /Met goal/); assert.match(html, />Met</); assert.match(html, /100%/);
    assert.match(renderToStaticMarkup(createElement(data.GoalList, { goals: [] })), /No goals yet/);

    const calls = [];
    const req = (path, body, method) => {
      calls.push({ path, body, method });
      if (method === "POST") return Promise.resolve(goalEntry);
      if (method === "PUT") return Promise.reject(new api.APIError(409, "This goal changed since you loaded it"));
      return Promise.resolve([{ ...goalEntry, version: 8, title: "Their title" }]);
    };
    const created = await data.saveGoalDraft({ request: req, person: "mila",
      editing: { mode: "create", baseline: data.emptyGoalForm() }, form });
    ok(created.ok); deep(calls[0], { path: "/health/goals?person=mila",
      body: { metric: "weight_kg", title: "Reach 60", start_value: 70, target_value: 60, start_on: "2026-01-01", target_on: "2026-03-01" }, method: "POST" });
    const conflict = await data.saveGoalDraft({ request: req, person: "mila",
      editing: { mode: "edit", id: 9, version: 7, baseline: { ...form, title: "Old" } }, form: { ...form, title: "Mine" } });
    ok(!conflict.ok); eq(conflict.conflict, true); eq(conflict.version, 8);
    deep([conflict.draft.title, conflict.draft.metric, conflict.draft.status], ["Mine", "weight_kg", "active"]);
    deep(calls.slice(1).map(call => [call.path, call.method]), [["/health/goals/9?person=mila", "PUT"], ["/health/goals?person=mila", undefined]]);
    eq(calls[1].body.version, 7); eq(calls[1].body.status, "active");
    const del = [];
    await data.deleteGoal(async (path, body, method) => { del.push([path, body, method]); return { deleted: 9 }; }, "mila", 9);
    deep(del, [["/health/goals/9?person=mila", undefined, "DELETE"]]);
  });

  it("validates and uploads documents (multipart), surfaces 413/415/422 and renders read-only rows", async () => {
    deep(data.validateDocumentUpload(" Guide ", "partner", { name: "guide.md", type: "text/markdown", size: 100 }), {});
    eq(data.validateDocumentUpload("", "private", null).title, "Title is required.");
    eq(data.validateDocumentUpload("x".repeat(201), "private", { name: "a.txt", type: "text/plain", size: 1 }).title, "Title must be 200 characters or fewer.");
    eq(data.validateDocumentUpload("Guide", "public", { name: "a.txt", type: "text/plain", size: 1 }).visibility, "Choose private, partner or household visibility.");
    eq(data.validateDocumentUpload("Guide", "private", null).file, "Choose a file to upload.");
    eq(data.validateDocumentUpload("Guide", "private", { name: "a.txt", type: "text/plain", size: 0 }).file, "The file is empty.");
    eq(data.validateDocumentUpload("Guide", "private", { name: "a.txt", type: "text/plain", size: data.MAX_DOCUMENT_BYTES + 1 }).file, "The document is larger than 5 MB.");
    eq(data.validateDocumentUpload("Guide", "private", { name: "a.png", type: "image/png", size: 1 }).file, "Upload a text, Markdown or PDF document.");
    deep(data.validateDocumentUpload("Guide", "private", { name: "guide.md", type: "", size: 1 }), {});
    deep(data.validateDocumentUpload("Guide", "private", { name: "guide.bin", type: "text/plain; charset=utf-8", size: 1 }), {});
    eq(data.formatBytes(512), "512 B"); eq(data.formatBytes(2048, { locale: "en-DK" }), "2 KB");
    eq(data.formatBytes(5 * 1024 * 1024), "5 MB"); eq(data.formatBytes(null), "—");

    const calls = [];
    const fetcher = async (url, init) => {
      calls.push({ url, init });
      return jsonResponse({ ...ownDoc, title: "Guide", visibility: "partner" });
    };
    const blob = new Blob(["hello"], { type: "text/plain" });
    const uploaded = await data.uploadHealthDocument({ fetcher, person: "mila", file: blob, filename: "guide.txt", title: " Guide ", visibility: "partner" });
    eq(uploaded.id, 11);
    eq(calls[0].url, "/admin/api/health/documents?person=mila");
    eq(calls[0].init.method, "POST");
    ok(calls[0].init.body instanceof FormData);
    eq(calls[0].init.body.get("title"), "Guide"); eq(calls[0].init.body.get("visibility"), "partner");
    const sentFile = calls[0].init.body.get("file");
    eq(sentFile.name, "guide.txt"); eq(await sentFile.text(), "hello");
    const failing = (status, detail) => async () => jsonResponse({ detail }, status);
    for (const [status, detail] of [[413, "The document is larger than 5 MB"], [415, "Upload a text, Markdown or PDF document."],
      [422, "That document contains a secret-looking string; remove it."]]) {
      await assert.rejects(() => data.uploadHealthDocument({ fetcher: failing(status, detail), person: null, file: blob, filename: "a.txt", title: "A", visibility: "private" }),
        error => error instanceof api.APIError && error.status === status && error.message === detail);
    }
    const del = [];
    await data.deleteDocument(async (path, body, method) => { del.push([path, body, method]); return { deleted: 11 }; }, "mila", 11);
    deep(del, [["/health/documents/11?person=mila", undefined, "DELETE"]]);

    const html = renderToStaticMarkup(createElement(data.DocumentTable, {
      documents: [ownDoc, { ...ownDoc, id: 12, title: "New", status: "pending", chunk_count: 0, bytes: 500 },
        { ...ownDoc, id: 13, title: "Broken", status: "failed", error: "Could not read PDF", chunk_count: 0 }, sharedDoc, householdDoc],
      personKey: "ada", onDelete: noop,
    }));
    assert.match(html, /Guide/); assert.match(html, /Indexed/); assert.match(html, /Pending/); assert.match(html, /Failed/);
    assert.match(html, /Could not read PDF/); assert.match(html, /text\/markdown/); assert.match(html, /2 KB/); assert.match(html, /500 B/);
    assert.match(html, /<td>3<\/td>/);
    assert.match(html, /aria-label="Delete Guide"/); assert.match(html, /aria-label="Delete New"/);
    assert.match(html, /Read-only · household/); assert.match(html, /Read-only · shared/);
    assert.doesNotMatch(html, /aria-label="Delete Partner plan"/); assert.doesNotMatch(html, /aria-label="Delete Household"/);
    assert.match(renderToStaticMarkup(createElement(data.DocumentTable, { documents: [], personKey: "ada" })), /No documents yet/);
    const uploadHtml = renderToStaticMarkup(createElement(data.DocumentUploadFields, {
      title: "", visibility: "private", errors: { title: "Title is required.", file: "Choose a file to upload." },
      disabled: true, onTitle: noop, onVisibility: noop, onFile: noop,
    }));
    assert.match(uploadHtml, /Document title/); assert.match(uploadHtml, /role="alert"[^>]*>Title is required\./);
    assert.match(uploadHtml, /accept="\.txt,\.md,\.markdown,\.pdf,text\/plain,text\/markdown,application\/pdf"/);
    assert.match(uploadHtml, /Text, Markdown or PDF, up to 5 MB\./);
  });

  it("validates entries, posts multipart with an idempotency key and reads the HealthHub reply", async () => {
    const base = { ...data.emptyEntryDraft(), date: "2026-12-22" };
    eq(data.isIsoDate("2026-02-30"), false); eq(data.isIsoDate("2026-12-22"), true);
    const weight = data.validateEntryDraft("weight", { ...base, weight_kg: 67.5 });
    deep(weight.errors, {}); deep(weight.fields, { date: "2026-12-22", weight_kg: "67.5" });
    assert.match(data.validateEntryDraft("weight", { ...base, weight_kg: 24.9 }).errors.weight_kg, /25 and 300/);
    assert.match(data.validateEntryDraft("weight", { ...base, weight_kg: null }).errors.weight_kg, /Enter your weight/);
    assert.match(data.validateEntryDraft("weight", { ...data.emptyEntryDraft(), weight_kg: 70 }).errors.date, /required/);
    const bp = data.validateEntryDraft("bp", { ...base, time: "08:30", systolic: 120, diastolic: 80, pulse: 60 });
    deep(bp.errors, {});
    deep(bp.fields, { measured_at: new Date("2026-12-22T08:30:00").toISOString(), systolic: "120", diastolic: "80", pulse: "60" });
    assert.match(data.validateEntryDraft("bp", { ...base, time: "25:00", systolic: 120, diastolic: 80 }).errors.time, /24-hour/);
    assert.match(data.validateEntryDraft("bp", { ...base, time: "08:30", systolic: 120.5, diastolic: 80 }).errors.systolic, /whole number/);
    assert.match(data.validateEntryDraft("bp", { ...base, time: "08:30", systolic: 120, diastolic: 80, pulse: 0 }).errors.pulse, /whole number/);
    deep(data.validateEntryDraft("body-comp", { ...base, body_fat_pct: 20.5, muscle_mass_kg: 30 }).fields,
      { date: "2026-12-22", body_fat_pct: "20.5", muscle_mass_kg: "30" });
    assert.match(data.validateEntryDraft("body-comp", { ...base, body_fat_pct: Number.POSITIVE_INFINITY }).errors.body_fat_pct, /finite/);
    const symptom = data.validateEntryDraft("symptom", { ...base, symptom: " Headache ", severity: 3, notes: "Evening" });
    deep(symptom.errors, {}); deep(symptom.fields, { date: "2026-12-22", symptom: "Headache", severity: "3", notes: "Evening" });
    assert.match(data.validateEntryDraft("symptom", { ...base, symptom: " ", severity: 3 }).errors.symptom, /Describe/);
    assert.match(data.validateEntryDraft("symptom", { ...base, symptom: "x", severity: 6 }).errors.severity, /1 to 5/);

    const fetchCalls = [];
    const fetcher = async (url, init) => {
      fetchCalls.push({ url, init });
      return jsonResponse({ date: "2026-12-22", matrix_user_id: "@ada:test", recorded_at: "2026-12-22T10:00:00Z", weight_kg: 67.5 });
    };
    const result = await data.submitHealthEntry({ fetcher, person: "mila", kind: "weight", fields: weight.fields, idempotencyKey: "key-123" });
    eq(result.weight_kg, 67.5);
    eq(fetchCalls[0].url, "/admin/api/health/entries/weight?person=mila");
    eq(fetchCalls[0].init.method, "POST"); eq(fetchCalls[0].init.headers["Idempotency-Key"], "key-123");
    ok(fetchCalls[0].init.body instanceof FormData);
    eq(fetchCalls[0].init.body.get("date"), "2026-12-22"); eq(fetchCalls[0].init.body.get("weight_kg"), "67.5");
    await assert.rejects(() => data.submitHealthEntry({ fetcher: async () => jsonResponse({ detail: { message: "Entry failed", trace_id: 9 } }, 500),
      person: null, kind: "weight", fields: weight.fields }), error => error.status === 500 && error.message === "Entry failed" && error.traceId === 9);
    eq(typeof data.newIdempotencyKey(), "string"); ok(data.newIdempotencyKey() !== data.newIdempotencyKey());

    assert.match(data.entryResultText("weight", { date: "2026-12-22", matrix_user_id: "@a", recorded_at: null, weight_kg: 67.5 }),
      /HealthHub saved weight 67[.,]5 kg for 22 Dec 2026\./);
    assert.match(data.entryResultText("bp", { date: "2026-12-22", measured_at: "2026-12-22T08:30:00Z", systolic: 120, diastolic: 80, pulse: null, readings: 2 }),
      /blood pressure 120\/80 mmHg for 22 Dec 2026 \(2 readings\)/);
    assert.match(data.entryResultText("body-comp", { date: "2026-12-22", body_fat_pct: 20.5, muscle_mass_kg: 30, fat_mass_kg: null,
      fat_free_mass_kg: null, body_water_pct: null, bone_mass_kg: null, body_composition_source: null }),
      /body fat 20[.,]5% · muscle mass 30 kg/);
    assert.match(data.entryResultText("symptom", { id: "abc", symptom: "Headache", severity: 3, notes: null, onset_at: "2026-12-22T09:00:00Z" }),
      /symptom Headache \(severity 3\/5\) for 22 Dec 2026/);

    const fields = kind => renderToStaticMarkup(createElement(data.EntryFormFields, {
      kind, draft: { ...base, severity: 3 }, errors: kind === "symptom" ? { severity: "Severity must be a whole number from 1 to 5." } : {},
      onChange: noop, onKind: noop,
    }));
    assert.match(fields("weight"), /Entry type/); assert.match(fields("weight"), /Weight \(kg\)/);
    assert.match(fields("bp"), /Systolic \(mmHg\)/); assert.match(fields("bp"), /Diastolic \(mmHg\)/); assert.match(fields("bp"), /Pulse \(bpm\)/);
    assert.match(fields("bp"), /Submit one reading per entry/);
    assert.match(fields("body-comp"), /Body fat \(%\)/); assert.match(fields("body-comp"), /Muscle mass \(kg\)/);
    assert.match(fields("symptom"), /Severity \(1–5\)/); assert.match(fields("symptom"), /role="alert"[^>]*>Severity must be a whole number from 1 to 5\./);
    const initial = renderToStaticMarkup(createElement(data.HealthDataTab, { request: noop, errors: noop }));
    assert.match(initial, /aria-label="My data sections"/); assert.match(initial, /aria-pressed="true">Facts</);
    assert.match(initial, /Loading your health data/);
    ok(data.DATA_SECTIONS.map(item => item.id).join(",") === "facts,goals,documents,entries");
  });

  it("wires Principles and My data, keeps the remaining placeholders and renders loading states", () => {
    const source = read("src/pages/health/tabs.tsx");
    assert.match(source, /import \{ HealthPrinciplesTab \} from "\.\/principles";/);
    assert.match(source, /import \{ HealthDataTab \} from "\.\/data";/);
    assert.match(source, /case "principles": return <HealthPrinciplesTab request=\{request\} errors=\{errors\} person=\{person\} \/>;/);
    assert.match(source, /case "data": return <HealthDataTab request=\{request\} errors=\{errors\} person=\{person\} \/>;/);
    const page = renderToStaticMarkup(createElement(tabs.HealthPage, { request: noop, errors: noop }));
    assert.match(page, /href="#\/health\/principles"[^>]*>Principles</);
    assert.match(page, /href="#\/health\/data"[^>]*>My data</);
    assert.match(renderToStaticMarkup(createElement(tabs.HealthPlaceholder, { tab: tabs.HEALTH_TABS[4] })), /Routines is not built yet/);
    assert.match(renderToStaticMarkup(createElement(principles.HealthPrinciplesTab, { request: noop, errors: noop })), /Loading principles/);
    assert.match(renderToStaticMarkup(createElement(data.HealthDataTab, { request: noop, errors: noop })), /Loading your health data/);
    eq(data.DATA_SECTIONS.map(item => item.id).join(","), "facts,goals,documents,entries");
    const dataSource = read("src/pages/health/data.tsx");
    for (const marker of ['aria-label="My data sections"', "setSection(item.id)", "entryKey.current", "idempotencyKey",
      "uploadHealthDocument", "FormData", "/health/entries/", "ConfirmButton", "useRef(newIdempotencyKey())"])
      ok(dataSource.includes(marker), `data missing ${marker}`);
    ok(!dataSource.includes("not built yet"));
  });
});
