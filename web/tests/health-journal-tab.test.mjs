// HG-05: Health › Journal tab and About text. JSX via Vite's SSR loader; synthetic fixtures, no network.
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
let server, journal, api;

before(async () => {
  server = await createServer({ root, configFile: false, logLevel: "error", appType: "custom",
    server: { middlewareMode: true, ws: false }, optimizeDeps: { noDiscovery: true, include: [] } });
  journal = await server.ssrLoadModule("/src/pages/health/journal.tsx");
  api = await server.ssrLoadModule("/src/lib/api.ts");
});
after(async () => { await server?.close(); });

const entry = (over = {}) => ({ id: 7, person_key: "ada", entry_on: "2026-12-20", entry: "Walked <b>to</b> work",
  positives: ["sun"], negatives: [], symptoms: ["headache"], mood: 4, energy: null, visibility: "private",
  created_at: "2026-12-20T18:00:00Z", ...over });
const revision = (rev, over = {}) => ({ id: rev, person_key: "ada", rev, text: `Text ${rev}`, updated_by: rev === 2 ? "hale" : "user",
  reason: rev === 2 ? "New walking habit" : null, reverted_from: null, created_at: "2026-12-01T10:00:00Z",
  diff: `--- about rev ${rev - 1}\n+++ about rev ${rev}\n@@ -1 +1 @@\n-Text ${rev - 1}\n+Text ${rev}`, ...over });
const htmlOf = (component, props) => renderToStaticMarkup(createElement(component, props));

describe("Health journal", () => {
  it("lists entries newest first per person, pages with the cursor and forwards 401", async () => {
    const calls = [], errors = [];
    const page = await journal.loadJournalPage(async path => { calls.push(path);
      return { entries: [entry(), entry({ id: 6, entry_on: "2026-12-19" }), { bad: 1 }], next_cursor: "2026-12-19~6",
        partner_entries: [entry({ id: 9, person_key: "bob", visibility: "partner" })] }; }, null, "mila");
    deep(calls, ["/health/journal?limit=20&person=mila"]);
    deep(page.entries.map(e => e.id), [7, 6]); eq(page.nextCursor, "2026-12-19~6"); eq(page.partnerEntries[0].id, 9);
    await journal.loadJournalPage(async path => { calls.push(path); return { entries: [], next_cursor: "2026-12-19~6" }; }, "2026-12-19~6", "");
    eq(calls[1], "/health/journal?limit=20&cursor=2026-12-19~6");
    const failed = await journal.loadJournalPage(async () => { throw new api.APIError(401, "Sign in to continue"); }, null, "", e => errors.push(e));
    eq(errors.length, 1); assert.match(failed.problem, /Sign in/);
    const html = htmlOf(journal.JournalView, { entries: page.entries, partnerEntries: page.partnerEntries,
      nextCursor: "c", onRefresh: noop, onLoadMore: noop, onEdit: noop, onDelete: noop });
    for (const text of ["Walked &lt;b&gt;to&lt;/b&gt; work", "2026-12-20", "mood 4/5", "Symptoms: headache", "Load more",
      "Shared by your partner", 'aria-label="Edit entry from 2026-12-20"', 'aria-label="Delete entry from 2026-12-19"'])
      ok(html.includes(text), `journal missing ${text}`);
    eq((html.match(/>Edit</g) ?? []).length, 2, "partner entries are read-only");
    assert.match(htmlOf(journal.JournalView, { entries: [] }), /No journal entries yet/);
    assert.match(htmlOf(journal.JournalView, { loading: true }), /Loading journal/);
    assert.match(htmlOf(journal.JournalView, { problem: "Down (trace 4)", onRefresh: noop }), /Could not load the journal: Down \(trace 4\).*Try again/);
  });

  it("validates drafts and writes with POST, PUT and DELETE", async () => {
    const bad = journal.journalBody({ ...journal.emptyJournalDraft("2026-12-22"), entry: "  " });
    deep(Object.keys(bad.errors), ["entry"]); eq(bad.body, null);
    const draft = journal.toJournalDraft(entry());
    const { body } = journal.journalBody({ ...draft, positives: "sun\n\n walk ", energy: "3" });
    deep(body, { entry_on: "2026-12-20", entry: "Walked <b>to</b> work", positives: ["sun", "walk"], negatives: [],
      symptoms: ["headache"], mood: 4, energy: 3, visibility: "private" });
    const sent = [], req = async (path, payload, method) => { sent.push([path, method]); return entry(); };
    await journal.saveJournalEntry(req, body, null, "mila");
    await journal.saveJournalEntry(req, body, 7, "");
    await journal.deleteJournalEntry(req, 7, "mila");
    deep(sent, [["/health/journal?person=mila", "POST"], ["/health/journal/7", "PUT"], ["/health/journal/7?person=mila", "DELETE"]]);
    const form = htmlOf(journal.JournalForm, { draft, editing: true, onChange: noop, onSave: noop, onCancel: noop });
    for (const text of ["Edit journal entry", "Mood (1–5)", "Shared with partner", "Save entry", "Cancel"]) ok(form.includes(text), text);
  });
});

describe("Health about text", () => {
  it("loads the about text and revisions, renders authors, reasons and the diff", async () => {
    const calls = [];
    const load = await journal.loadAbout(async path => { calls.push(path);
      return path.startsWith("/health/about/revisions") ? { revisions: [revision(2), revision(1)] }
        : { person_key: "ada", text: "Text 2", rev: 2, updated_by: "hale", updated_at: "2026-12-01T10:00:00Z" }; }, "mila");
    deep(calls.sort(), ["/health/about/revisions?person=mila", "/health/about?person=mila"]);
    eq(load.about.rev, 2); deep(load.revisions.map(r => r.rev), [2, 1]);
    deep(journal.diffLines(revision(2).diff).map(l => l.kind), ["meta", "meta", "meta", "remove", "add"]);
    const html = htmlOf(journal.AboutView, { about: load.about, revisions: load.revisions, openRev: 2, onRefresh: noop });
    for (const text of ["Text 2", "Revision 2", "Current", "Hale", "Reason: New walking habit", "You",
      'aria-expanded="true"', "diff-add", "+Text 2", 'aria-label="Revert to revision 1"'])
      ok(html.includes(text), `about missing ${text}`);
    ok(!html.includes('aria-label="Revert to revision 2"'), "no revert on the current revision");
    assert.match(htmlOf(journal.AboutView, { about: { text: "", rev: 0, updated_by: null, updated_at: null } }), /No about text yet/);
    assert.match(htmlOf(journal.AboutView, { about: load.about, conflict: true }), /The about text changed since you opened it/);
    const kept = htmlOf(journal.AboutView, { about: load.about, conflict: true, editing: true, draft: "my unsaved words" });
    assert.match(kept, /Your draft is kept/);
    assert.match(kept, /my unsaved words/);
  });

  it("reverts with expected_rev and surfaces 409 for a reload", async () => {
    const sent = [];
    const ok200 = async (path, payload, method) => { sent.push({ path, payload, method }); return { rev: 3 }; };
    await journal.revertAbout(ok200, 1, 2, "mila");
    deep(sent, [{ path: "/health/about/revert?person=mila", payload: { rev: 1, expected_rev: 2 }, method: "POST" }]);
    await journal.saveAbout(ok200, "New.", 3, "");
    deep(sent[1], { path: "/health/about", payload: { text: "New.", expected_rev: 3 }, method: "PUT" });
    const conflict = async () => { throw new api.APIError(409, "The about text changed since you loaded it"); };
    await assert.rejects(journal.revertAbout(conflict, 1, 2), error => error.status === 409);
    const source = read("src/pages/health/journal.tsx");
    for (const marker of ["status === 409", "setConflict(true)", "await reloadAbout()", "revertAbout(request, rev, about.rev, person)",
      "status === 401", "healthPath(person,"]) ok(source.includes(marker), `journal missing ${marker}`);
    assert.doesNotMatch(source, /dangerouslySetInnerHTML/);
  });

  it("wires the Journal tab", () => {
    const source = read("src/pages/health/tabs.tsx");
    for (const marker of ['import { HealthJournalTab } from "./journal";', '{ id: "journal", label: "Journal" }',
      'case "journal": return <HealthJournalTab request={request} errors={errors} person={person} />;'])
      ok(source.includes(marker), `tabs missing ${marker}`);
  });
});
