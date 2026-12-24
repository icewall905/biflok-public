// MT-27: the Mail page's Settings tab. The rules editor's helpers are imported as code from
// rules-edit.ts (it has no React import); the page loads through Vite's SSR loader so its exports
// are the real modules and its views render to markup. Every payload is synthetic and no request
// leaves the process (the views take the console's `request`).
import assert from "node:assert/strict";

// Minimal browser globals before the modules load: the router and `Tabs` read `location`.
globalThis.location ??= { hash: "", search: "", protocol: "http:" };
globalThis.window ??= { addEventListener() {}, removeEventListener() {} };
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { after, before, describe, it } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

import {
  addRule, editRule, emptyRule, indexRuleError, matcherText, moveRule, removeRule, ruleDraft, rulesPayload,
} from "../src/pages/mail-triage/rules-edit.ts";

const root = fileURLToPath(new URL("..", import.meta.url));
const read = (path) => readFileSync(`${root}/${path}`, "utf8");
const noop = () => undefined;

let server;
let settings;
let api;
let ui;
let view;

before(async () => {
  server = await createServer({
    root,
    configFile: false,
    logLevel: "error",
    appType: "custom",
    server: { middlewareMode: true, ws: false },
    optimizeDeps: { noDiscovery: true, include: [] },
  });
  settings = await server.ssrLoadModule("/src/pages/mail-triage/settings.tsx");
  api = await server.ssrLoadModule("/src/lib/api.ts");
  ui = await server.ssrLoadModule("/src/ui/index.ts");
  view = await server.ssrLoadModule("/src/lib/mail-triage-view.ts");
});

after(async () => {
  await server.close();
});

const profile = (over = {}) => ({
  id: 1, person_key: "p1", account_id: 5,
  account: { id: 5, label: "Home mail", username: "me", host: "imap.test" },
  name: "Personal mail", folder: "INBOX", enabled: true, dry_run: true, poll_seconds: 60,
  backfill_unread_days: 0, trusted_senders: "boss@example.test", important_rules: "Invoices matter.",
  not_important_rules: "Newsletters can wait.", extra_instructions: "", offer_interests: "Garden gear",
  rules: [{ match: { from: "*@bank.test" }, then: "important" }],
  uncertain_threshold: 0.8, mark_important_read: true, skip_if_read: true, fetch_images: false,
  trusted_always_important: false, max_attempts: 12, retry_seconds: 120, max_body_chars: 30000,
  model_role: "primary", channels: ["matrix"], retention_days: 365, excerpt_retention_days: 30,
  cursor: { uidvalidity: 1, last_seen_uid: 10 }, last_poll_at: null, next_poll_at: null, last_error: null,
  error_since: null, outage_alerted: false, version: 3, created_at: "2026-12-01T00:00:00Z",
  updated_at: "2026-12-19T00:00:00Z", created_by: null, status: "dry_run", ...over,
});

const defaults = {
  criteria: {
    trusted_senders: "", important_rules: "Default important.", not_important_rules: "Default not important.",
    extra_instructions: "", offer_interests: "",
  },
  settings: { poll_seconds: 60, dry_run: true },
};

const imapAccount = { id: 5, kind: "imap", label: "Home mail", enabled: true,
  config: { username: "me", host: "imap.test" } };

const channelsResponse = { updated_at: "2026-12-19T00:00:00Z", channels: [
  { kind: "matrix", target: "!room:test", priority: 1, enabled: true,
    quiet_hours: { start: "22:00", end: "07:00" } },
  { kind: "matrix", target: "!other:test", priority: 2, enabled: true, quiet_hours: null },
  { kind: "ntfy", target: "topic", priority: 3, enabled: true, quiet_hours: null },
] };

const stubRequest = () => Promise.resolve({});

describe("the rules editor's reorder helper (rules-edit.ts, imported as code)", () => {
  const rules = () => [
    { matchKind: "from", pattern: "a@x", then: "important" },
    { matchKind: "subject_regex", pattern: "b", then: "not_important" },
    { matchKind: "from", pattern: "c@x", then: "ask_model" },
  ];

  it("moves a rule up and down, swapping exactly the two neighbours", () => {
    const [a, b, c] = rules();
    assert.deepEqual(moveRule([a, b, c], 1, -1), [b, a, c]);
    assert.deepEqual(moveRule([a, b, c], 1, 1), [a, c, b]);
    assert.deepEqual(moveRule([a, b, c], 0, 1), [b, a, c]);
    assert.deepEqual(moveRule([a, b, c], 2, -1), [a, c, b]);
  });

  it("leaves the order alone at the edges and for out-of-range moves", () => {
    const [a, b, c] = rules();
    assert.deepEqual(moveRule([a, b, c], 0, -1), [a, b, c], "the first rule cannot move up");
    assert.deepEqual(moveRule([a, b, c], 2, 1), [a, b, c], "the last rule cannot move down");
    assert.deepEqual(moveRule([a, b, c], 5, 1), [a, b, c]);
    assert.deepEqual(moveRule([a, b, c], -1, 1), [a, b, c]);
    assert.deepEqual(moveRule([a, b, c], 0.5, 1), [a, b, c], "a fractional index is refused");
    assert.deepEqual(moveRule([], 0, 1), []);
  });

  it("never mutates the list it is given and returns a new array", () => {
    const input = rules();
    const snapshot = input.slice();
    const moved = moveRule(input, 0, 1);
    assert.deepEqual(input, snapshot, "the input order is untouched");
    assert.notStrictEqual(moved, input);
  });

  it("adds, removes and edits rules, and a kind change starts the pattern empty", () => {
    const [a, b] = rules();
    assert.deepEqual(addRule([a, b]).length, 3);
    assert.deepEqual(addRule([a, b])[2], emptyRule());
    assert.deepEqual(removeRule([a, b], 0), [b]);
    assert.deepEqual(removeRule([a, b], 5), [a, b]);
    assert.deepEqual(editRule([a, b], 1, { pattern: "news" })[1].pattern, "news");
    const switched = editRule([a, b], 1, { matchKind: "from" });
    assert.equal(switched[1].matchKind, "from");
    assert.equal(switched[1].pattern, "", "a glob must not be read back as a regex");
    assert.deepEqual(editRule([a, b], 9, { pattern: "x" }), [a, b], "an unknown index changes nothing");
  });

  it("turns drafts into the API's Rule shape and reads stored rules back", () => {
    assert.deepEqual(rulesPayload([{ matchKind: "from", pattern: "*@bank.test", then: "important" }]),
      [{ match: { from: "*@bank.test" }, then: "important" }]);
    assert.deepEqual(rulesPayload([{ matchKind: "subject_regex", pattern: "(?i)news", then: "ask_model" }]),
      [{ match: { subject_regex: "(?i)news" }, then: "ask_model" }]);
    assert.deepEqual(ruleDraft({ match: { from: "*@bank.test" }, then: "important" }),
      { matchKind: "from", pattern: "*@bank.test", then: "important" });
    assert.deepEqual(ruleDraft({ match: { subject_regex: "x" }, then: "not_important" }),
      { matchKind: "subject_regex", pattern: "x", then: "not_important" });
    // A stored rule round-trips through the editor unchanged.
    const stored = { match: { from: "*@bank.test" }, then: "important" };
    assert.deepEqual(rulesPayload([ruleDraft(stored)]), [stored]);
  });

  it("parses the server's 422 detail into per-rule errors and labels a matcher", () => {
    const errors = indexRuleError("rule 0: empty pattern; rule 2: bad regex");
    assert.equal(errors.get(0), "empty pattern");
    assert.equal(errors.get(2), "bad regex");
    assert.equal(errors.size, 2);
    assert.equal(indexRuleError("something else entirely").size, 0);
    assert.equal(matcherText({ matchKind: "from", pattern: "*@x", then: "important" }), "from *@x");
    assert.equal(matcherText({ matchKind: "subject_regex", pattern: "", then: "important" }), "subject matches …");
  });
});

describe("the version-conflict message", () => {
  it("is the wording a 409 save shows, for the kit's PUT and the page's own writes alike", () => {
    assert.equal(typeof settings.VERSION_CONFLICT_MESSAGE, "string");
    assert.ok(settings.VERSION_CONFLICT_MESSAGE.length > 20);
    assert.equal(settings.saveProblemText(new api.APIError(409, "version mismatch")),
      settings.VERSION_CONFLICT_MESSAGE);
    assert.equal(settings.saveProblemText(new api.APIError(409, "changed elsewhere")),
      settings.VERSION_CONFLICT_MESSAGE, "the server's own detail does not leak into the wording");
  });

  it("keeps the contract's wording for other failures", () => {
    assert.equal(settings.saveProblemText(new api.APIError(403, "no")),
      "You can only see your own mailboxes");
    assert.equal(settings.saveProblemText(new api.APIError(422, "rule 0: empty pattern")),
      "rule 0: empty pattern");
    assert.equal(settings.saveProblemText(new Error("boom")), "boom");
  });

  it("matches the kit's own stale message, so useSettingsForm's 409 says the same sentence", () => {
    const form = read("src/ui/form.ts");
    assert.ok(form.includes(settings.VERSION_CONFLICT_MESSAGE),
      "ui/form.ts staleMessage and the page's message must stay in step");
    const source = read("src/pages/mail-triage/settings.tsx");
    assert.match(source, /useSettingsForm</, "the save goes through the kit's form");
    assert.match(source, /<SaveBar[\s\S]{0,200}error=\{localError \|\| form\.error\}/,
      "the SaveBar shows the form's error, which is the conflict message on a 409");
  });

  it("renders in the SaveBar as an alert", () => {
    const html = renderToStaticMarkup(createElement(ui.SaveBar, {
      saving: false, dirty: true, onSave: noop, onDiscard: noop,
      error: settings.VERSION_CONFLICT_MESSAGE,
    }));
    assert.match(html, /role="alert"/);
    assert.ok(html.includes(settings.VERSION_CONFLICT_MESSAGE));
  });
});

describe("the settings page's contract paths and sections", () => {
  const source = read("src/pages/mail-triage/settings.tsx");

  it("reads the accounts and channels APIs the other pages use, and the profile routes of 05", () => {
    assert.ok(source.includes('"/me/accounts"'), "the account dropdown is the accounts page's call");
    assert.ok(source.includes('"/me/channels"'), "the channels are the notifications API's call");
    assert.ok(source.includes('"/mail-triage/defaults"'));
    assert.ok(source.includes('"/mail-triage/profiles"'), "list and create");
    assert.ok(source.includes("`/mail-triage/profiles/${encodeURIComponent(profileId)}`"), "load one");
    assert.ok(source.includes("`/mail-triage/profiles/${profile.id}`"), "the editor's profile path");
    assert.ok(source.includes("${profilePath}/folders"));
    assert.ok(source.includes("${profilePath}/recent?limit=20"));
    assert.ok(source.includes("${profilePath}/test`"), "Try it classifies through /test");
    assert.ok(source.includes("${profilePath}/test-alert"), "Send test alert");
    assert.ok(source.includes('?keep_history=${keepHistory}'), "delete carries the history choice");
    assert.match(source, /"PUT"/, "save is a PUT with the version");
    assert.match(source, /"DELETE"/);
    assert.match(source, /version: draft\.version/, "the optimistic version travels with the draft");
  });

  it("has every section of 07 §7.4 and marks the design spots", () => {
    for (const title of ["Mailbox", "What matters to me", "Rules", "Behaviour", "Notifications",
      "Try it", "Danger zone", "Set up a mailbox", "Mail cache"]) {
      assert.ok(source.includes(`title="${title}"`), `section ${title}`);
    }
    assert.match(source, /<div className="mail-settings">/);
    assert.match(source, /<div className="mail-settings-grid">/);
    assert.match(source, /<Section title="Signature" className="mail-settings-card">/);
    assert.match(source, /<Section title="Mail cache" className="mail-settings-card">/);
    assert.match(source, /<Section title="Mailboxes" className="mail-settings-card">/);
    assert.match(source, /<Section title="Set up a mailbox" className="mail-settings-card">/);
    assert.doesNotMatch(source, /TODO\(design\)/);
    assert.match(source, /className="mt-panel"/);
    assert.match(source, /dry run/i, "the dry-run explanation is present");
    assert.match(source, /never stored/, "the fetch-images privacy note is present");
    assert.match(source, /Connect a mail account/, "the link to the accounts page is present");
    assert.match(source, /\/me\/notifications/, "quiet hours link to where they are edited");
  });

  it("is wired into the page switch and the placeholder is gone from main", () => {
    const main = read("src/main.tsx");
    assert.match(main, /case "mailtriage\.settings\.index": return <MailTriageSettingsIndexPage/);
    assert.match(main, /case "mailtriage\.settings": return <MailTriageSettingsPage/);
    assert.doesNotMatch(main, /MailTriagePendingPage/);
  });
});

describe("the settings page's pure helpers", () => {
  it("offers only enabled IMAP accounts and keeps a stored account selectable", () => {
    const caldav = { id: 2, kind: "caldav", label: "Cal", enabled: true, config: {} };
    const disabled = { id: 3, kind: "imap", label: "Old mail", enabled: false, config: {} };
    assert.deepEqual(settings.imapAccounts([imapAccount, caldav, disabled]).map(a => a.id), [5]);
    assert.equal(settings.accountLabel(imapAccount), "Home mail — me@imap.test");
    assert.equal(settings.accountLabel({ ...imapAccount, config: {} }), "Home mail");
    const options = settings.accountOptions([imapAccount, disabled], "3", "Old mail");
    assert.deepEqual(options.map(option => option.value), ["", "3", "5"],
      "the stored but disabled account stays, labelled from the profile");
    assert.deepEqual(settings.accountOptions([imapAccount], "").map(option => option.value), ["", "5"]);
  });

  it("builds the channel choices once per kind and keeps stored kinds the list lost", () => {
    const choices = settings.channelChoices(channelsResponse.channels, ["gotify"]);
    assert.deepEqual(choices.map(choice => choice.kind), ["matrix", "ntfy", "gotify"],
      "two Matrix channels collapse to one kind; the stored Gotify is kept");
    assert.equal(choices[0].label, "Matrix — !room:test");
    assert.equal(choices[0].quiet, "22:00–07:00");
    assert.equal(choices[1].quiet, null);
    assert.equal(choices[2].label, "Gotify");
  });

  it("toggles a channel in and out of the stored list", () => {
    assert.deepEqual(settings.toggleChannel(["matrix"], "matrix"), []);
    assert.deepEqual(settings.toggleChannel([], "ntfy"), ["ntfy"]);
    assert.deepEqual(settings.toggleChannel(["matrix"], "ntfy"), ["matrix", "ntfy"]);
  });

  it("keeps the stored folder selectable and labels a recent message as text", () => {
    assert.deepEqual(settings.folderOptions(["INBOX", "Archive"], "Sent").map(o => o.value),
      ["Sent", "INBOX", "Archive"]);
    assert.deepEqual(settings.folderOptions(["INBOX"], "INBOX").map(o => o.value), ["INBOX"]);
    assert.equal(settings.recentLabel({ uid: 1, date: "2026-12-19T10:00:00Z", from: "a@b.test",
      subject: "Hi", unread: true }), "2026-12-19 — a@b.test — Hi");
    assert.equal(settings.recentLabel({ uid: 2, date: null, from: null, subject: null, unread: false }),
      "no date — unknown sender — (no subject)");
  });

  it("round-trips a profile through the draft and the PUT body", () => {
    const stored = profile();
    const draft = settings.draftFromProfile(stored);
    assert.equal(draft.version, 3);
    assert.equal(draft.accountId, "5");
    assert.deepEqual(draft.channels, ["matrix"]);
    const body = settings.updateBody(draft);
    assert.equal(body.version, 3, "the optimistic version is sent");
    assert.equal(body.account_id, 5);
    assert.equal(body.name, "Personal mail");
    assert.deepEqual(body.rules, stored.rules, "the rules round-trip unchanged");
    assert.deepEqual(body.channels, ["matrix"]);
    assert.equal(body.dry_run, true);
    assert.equal(body.uncertain_threshold, 0.8);
    const detached = settings.updateBody(settings.draftFromProfile(profile({ account_id: null, account: null })));
    assert.equal(detached.account_id, null, "a kept-history profile sends no account");
  });

  it("builds a new profile from the defaults, dry run on", () => {
    const draft = settings.newProfileDraft(defaults);
    assert.equal(draft.dryRun, true);
    assert.equal(draft.folder, "INBOX");
    assert.equal(draft.importantRules, "Default important.");
    const body = settings.newProfileBody({ ...draft, accountId: "5", name: "  New box  " });
    assert.equal(body.account_id, 5);
    assert.equal(body.name, "New box", "the name is trimmed");
    assert.equal(body.dry_run, true);
    assert.equal(body.important_rules, "Default important.");
    assert.equal(settings.newProfileDraft(null).importantRules, "", "no defaults, empty fields");
  });

  it("reads the Try-it answer in both the flat and the nested shape", () => {
    const flat = settings.testResultView({ important: true, confidence: 0.92, category: "financial",
      reason: "A card payment.", notification: "Pay now", suspicious: true, upgraded: false,
      decided_by: "model", model_name: "m1" });
    assert.equal(flat.important, true);
    assert.equal(flat.confidence, 0.92);
    assert.equal(flat.modelName, "m1");
    assert.equal(flat.suspicious, true);
    const nested = settings.testResultView({ classification: { important: false, confidence: 0.5,
      category: "spam", reason: "Bulk mail.", notification: "", suspicious: false, upgraded: true,
      decided_by: "rule:0", model_name: null }, model_name: "m2", latency_ms: 12 });
    assert.equal(nested.important, false);
    assert.equal(nested.upgraded, true);
    assert.equal(nested.decidedBy, "rule:0");
    assert.equal(nested.modelName, "m2", "the outer model name is the fallback");
    assert.equal(settings.testResultView(null), null);
    assert.equal(settings.testResultView("nope"), null);
    assert.equal(settings.testResultView({}), null);
    assert.equal(settings.testResultView({ classification: "nope" }), null);
  });
});

describe("the settings views render", () => {
  it("renders the rules editor with its reorder buttons and inline errors", () => {
    const rules = [
      { matchKind: "from", pattern: "*@bank.test", then: "important" },
      { matchKind: "subject_regex", pattern: "news", then: "ask_model" },
    ];
    const html = renderToStaticMarkup(createElement(settings.RulesEditor, {
      rules, errors: new Map([[1, "bad regex"]]), onChange: noop,
    }));
    assert.match(html, /Rule 1 — from \*@bank\.test/);
    assert.match(html, /Rule 2 — subject matches news/);
    assert.match(html, /aria-label="Move rule 1 up"[^>]*disabled/, "the first rule cannot move up");
    assert.match(html, /aria-label="Move rule 2 down"[^>]*disabled/, "the last rule cannot move down");
    assert.match(html, /aria-label="Move rule 2 up"/);
    assert.match(html, /aria-label="Remove rule 1"/);
    assert.match(html, />Add rule</);
    assert.match(html, /bad regex/, "the server's 422 shows inline beside its rule");
    assert.match(html, /role="alert"/);
    const empty = renderToStaticMarkup(createElement(settings.RulesEditor, {
      rules: [], errors: new Map(), onChange: noop,
    }));
    assert.match(empty, /No rules yet/);
  });

  it("renders the Try-it result as text with its no-action note", () => {
    const html = renderToStaticMarkup(createElement(settings.TestResultCard, { view: {
      important: true, confidence: 0.92, category: "financial", reason: "A card payment.",
      notification: "Pay now", suspicious: false, upgraded: true, decidedBy: "model", modelName: "m1",
    } }));
    assert.match(html, /Important/);
    assert.match(html, /92%/);
    assert.match(html, /financial/);
    assert.match(html, /A card payment\./);
    assert.match(html, /Pay now/);
    assert.match(html, /Uncertain → important/);
    assert.match(html, /Nothing was written to the mailbox and no alert was sent/);
  });

  it("renders the index with the profiles, the create form pre-filled, and the empty states", () => {
    const html = renderToStaticMarkup(createElement(settings.SettingsIndexView, {
      profiles: [profile()], profilesProblem: null, accounts: [imapAccount], accountsProblem: null,
      defaults, request: stubRequest,
    }));
    assert.match(html, /Personal mail/);
    assert.match(html, /href="#\/mail\/settings\/1"/);
    assert.match(html, />Open settings</);
    assert.match(html, /Dry run/);
    assert.match(html, /Set up a mailbox/);
    assert.match(html, /Home mail — me@imap\.test/, "the account dropdown lists the IMAP account");
    assert.match(html, /Default important\./, "the criteria start from GET /defaults");
    assert.match(html, /On for a new mailbox/, "the dry-run explanation is present");
    assert.match(html, />Create mailbox</);

    const noAccounts = renderToStaticMarkup(createElement(settings.SettingsIndexView, {
      profiles: [], profilesProblem: null, accounts: [], accountsProblem: null,
      defaults: null, request: stubRequest,
    }));
    assert.match(noAccounts, /No mailbox is triaged yet/);
    assert.match(noAccounts, /No mail account connected/);
    assert.match(noAccounts, /href="#\/me\/accounts"/);
    assert.match(noAccounts, /Connect a mail account/);
  });

  it("renders the editor's sections from a loaded profile", () => {
    const html = renderToStaticMarkup(createElement(settings.ProfileEditor, {
      profile: profile(), request: stubRequest,
    }));
    for (const title of ["Mailbox", "What matters to me", "Rules", "Behaviour", "Notifications",
      "Try it", "Danger zone"]) {
      assert.ok(html.includes(`>${title}<`), `section ${title}`);
    }
    assert.match(html, /class="save-bar"/, "the kit's SaveBar is there");
    assert.match(html, /Home mail/, "the stored account stays selectable while accounts load");
    assert.match(html, /\*@bank\.test/, "the stored rule is edited, not dropped");
    assert.match(html, /Rule 1/);
    assert.match(html, /the default for a new mailbox/, "the dry-run explanation");
    assert.match(html, /images are never stored/, "the fetch-images privacy note");
    assert.match(html, /None chosen means your usual channels/);
    assert.match(html, /In v1 alerts follow those usual channels/);
    assert.match(html, /href="#\/me\/notifications"/, "quiet hours link out");
    assert.match(html, />Send test alert</);
    assert.match(html, />Classify \(no action\)</);
    assert.match(html, /Keep the message history/, "the delete choice");
    assert.match(html, />Delete this mailbox</);
    assert.match(html, /Invoices matter\./, "the stored criteria are pre-filled");
  });

  it("renders and saves the mail signature with blank clearing and a 500-character cap", () => {
    // The helper mirrors the server preference: whitespace-only clears, text is kept (≤500).
    assert.equal(view.SIGNATURE_MAX, 500);
    assert.deepEqual(view.signatureBody("  Hugo\n\nSkriv til mig  "),
      { signature: "  Hugo\n\nSkriv til mig  " });
    assert.deepEqual(view.signatureBody("   \n  "), { signature: "" });
    assert.deepEqual(view.signatureBody(""), { signature: "" });
    assert.equal(view.signatureBody("s".repeat(600)).signature.length, 500);

    // The Signature section renders with the stored value, the hint and the Save button; a
    // preferences load failure warns without blocking the profile list.
    const loaded = renderToStaticMarkup(createElement(settings.SettingsIndexView, {
      profiles: [profile()], profilesProblem: null, accounts: [imapAccount], accountsProblem: null,
      defaults, request: stubRequest, signature: "Hugo\nSkriv til mig",
    }));
    assert.match(loaded, />Signature</);
    assert.doesNotMatch(loaded, />Signature saved</);
    assert.match(loaded, /<textarea rows="4" maxLength="500"/);
    assert.match(loaded, /Hugo&#x27;s|Hugo\n|Hugo&#x0A;Skriv|Hugo&#10;Skriv|Hugo/);
    assert.match(loaded, /Appended to mail Postmaster composes; blank removes it\./);
    assert.match(loaded, />Save signature</);
    assert.match(loaded, /Personal mail/, "profiles still render next to the signature");

    const failed = renderToStaticMarkup(createElement(settings.SettingsIndexView, {
      profiles: [profile()], profilesProblem: null, accounts: [imapAccount], accountsProblem: null,
      defaults, request: stubRequest, signature: null, preferencesProblem: "offline",
    }));
    assert.match(failed, /Could not load your signature: offline/);
    assert.match(failed, /Personal mail/, "a preferences failure does not hide the profiles");
    assert.match(failed, />Save signature</, "the signature can still be written");

    // Wiring: GET /mail/preferences runs in parallel with the index loads; Save PUTs the body.
    const source = read("src/pages/mail-triage/settings.tsx");
    assert.match(source, /settle\(request<MailPreferences>\(PREFERENCES_PATH\)\)/);
    assert.match(source, /PREFERENCES_PATH, body, "PUT"/);
    assert.match(source, /const body = signatureBody\(signatureValue\);/);
    assert.match(source, /setSignatureLine\(\{ tone: "ok", text: "Signature saved" \}\);/);
    assert.match(source, /setSignatureLine\(\{ tone: "error", text: problemText\(error\) \}\);/);
    assert.match(source, /preferencesProblem=\{phase\.preferencesProblem\}/);
    assert.match(source, /value=\{signatureValue\} disabled=\{signatureBusy\}/);
    assert.match(source, /onChange=\{event => \{ setSignatureValue\(event\.target\.value\); setSignatureLine\(null\); \}\}/);
    assert.match(source, /<Button variant="primary" busy=\{signatureBusy\} disabled=\{signatureBusy\}/);
    assert.match(source, /<div className="mail-settings-form">/);
    assert.match(loaded, /class="page-section mail-settings-card"/);
  });

  it("offers the cache months options and validates the cache PUT body", () => {
    assert.equal(view.CACHE_PATH, "/mail/cache");
    assert.deepEqual(view.CACHE_MONTH_CHOICES, [3, 6, 12, 24]);
    assert.deepEqual(view.cacheMonthOptions(), [
      { value: "3", label: "3 months" },
      { value: "6", label: "6 months" },
      { value: "12", label: "12 months (default)" },
      { value: "24", label: "24 months" },
    ]);
    assert.deepEqual(view.cacheMonthsBody("6"), { months: 6 });
    assert.deepEqual(view.cacheMonthsBody("24"), { months: 24 });
    assert.deepEqual(view.cacheMonthsBody(12), { months: 12 });
    assert.deepEqual(view.cacheMonthsBody(3), { months: 3 });
    for (const bad of ["", "abc", "9", "12.5", 0, 48, -3, NaN]) {
      const result = view.cacheMonthsBody(bad);
      assert.ok("error" in result && typeof result.error === "string" && result.error.length > 0,
        `rejects ${String(bad)}`);
    }
    assert.equal(view.cacheMonthsOrDefault(6), 6);
    assert.equal(view.cacheMonthsOrDefault("24"), 24);
    assert.equal(view.cacheMonthsOrDefault(undefined), 12);
    assert.equal(view.cacheMonthsOrDefault(null), 12);
    assert.equal(view.cacheMonthsOrDefault(9), 12);
  });

  it("renders and saves the Mail cache setting with a warning that does not hide other sections", () => {
    const loaded = renderToStaticMarkup(createElement(settings.SettingsIndexView, {
      profiles: [profile()], profilesProblem: null, accounts: [imapAccount], accountsProblem: null,
      defaults, request: stubRequest, cacheMonths: 24,
    }));
    assert.match(loaded, />Mail cache</);
    assert.match(loaded, />Cache mail for search</);
    assert.match(loaded, /<select[^>]*>[\s\S]*<option value="3">3 months<\/option>/);
    assert.match(loaded, /<option value="6">6 months<\/option>/);
    assert.match(loaded, /<option value="12">12 months \(default\)<\/option>/);
    assert.match(loaded, /<option value="24" selected="">24 months<\/option>/);
    assert.match(loaded, /Mailbox search filters messages cached locally \(without attachments\) from this period instantly\. Pressing Enter searches the mail server\./);
    assert.match(loaded, />Save cache setting</);
    assert.doesNotMatch(loaded, />Cache setting saved</);
    assert.match(loaded, /class="page-section mail-settings-card"/);
    assert.match(loaded, /class="mail-settings-form"/);
    assert.match(loaded, /Personal mail/, "profiles still render next to the cache setting");

    const fallback = renderToStaticMarkup(createElement(settings.SettingsIndexView, {
      profiles: [], profilesProblem: null, accounts: [], accountsProblem: null,
      defaults: null, request: stubRequest,
    }));
    assert.match(fallback, /<option value="12" selected="">12 months \(default\)<\/option>/,
      "the default is 12 months when the prop is absent");

    const failed = renderToStaticMarkup(createElement(settings.SettingsIndexView, {
      profiles: [profile()], profilesProblem: null, accounts: [imapAccount], accountsProblem: null,
      defaults, request: stubRequest, cacheMonths: 12, cacheProblem: "offline",
    }));
    assert.match(failed, /Could not load the mail cache setting: offline/);
    assert.match(failed, /Personal mail/, "a cache load failure does not hide the profiles");
    assert.match(failed, />Save cache setting</, "the cache setting can still be written");
  });

  it("loads /mail/cache in parallel and PUTs the validated months body", () => {
    const source = read("src/pages/mail-triage/settings.tsx");
    assert.match(source, /settle\(request<MailCacheSettings>\(CACHE_PATH\)\)/);
    assert.match(source, /Promise\.all\(\[[\s\S]*?settle\(request<MailPreferences>\(PREFERENCES_PATH\)\),[\s\S]*?settle\(request<MailCacheSettings>\(CACHE_PATH\)\),[\s\S]*?\]\)\.then\(\(\[profiles, accounts, defaults, preferences, cache\]\) => \{/);
    assert.match(source, /cacheMonths: cacheMonthsOrDefault\(cache\.value\?\.months\),\s*cacheProblem: cache\.problem,/);
    assert.match(source, /cacheMonths=\{phase\.cacheMonths\} cacheProblem=\{phase\.cacheProblem\}/);
    assert.match(source, /const body = cacheMonthsBody\(cacheValue\);/);
    assert.match(source, /request<MailCacheSettings>\(CACHE_PATH, body, "PUT"\)/);
    assert.match(source, /setCacheLine\(\{ tone: "ok", text: "Cache setting saved" \}\);/);
    assert.match(source, /setCacheLine\(\{ tone: "error", text: problemText\(error\) \}\);/);
    assert.match(source, /Could not load the mail cache setting: \{cacheProblem\}/);
    assert.match(source, /value=\{cacheValue\} disabled=\{cacheBusy\}/);
    assert.match(source, /onChange=\{value => \{ setCacheValue\(value\); setCacheLine\(null\); \}\}/);
    assert.match(source, /<Button variant="primary" busy=\{cacheBusy\} disabled=\{cacheBusy\}/);
    assert.match(source, /setCacheValue\(String\(cacheMonthsOrDefault\(cacheMonths\)\)\)/);
  });
});
