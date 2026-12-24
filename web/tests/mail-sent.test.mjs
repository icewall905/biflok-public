// MC-20: the Mail page's Sent tab (04 §4.4), the IMAP form's outgoing server fields (04 §4.5,
// 02 §2.2) and the Settings signature area. The labels and mappings are exercised as code through
// Vite's SSR loader and the views render to static markup; no request leaves the process.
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
const read = (path) => readFileSync(`${root}/${path}`, "utf8");
const pending = () => new Promise(() => {});

let server;
let sent;
let accounts;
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
  view = await server.ssrLoadModule("/src/lib/mail-triage-view.ts");
  sent = await server.ssrLoadModule("/src/pages/mail-triage/sent.tsx");
  accounts = await server.ssrLoadModule("/src/pages/connections/accounts.tsx");
});

after(async () => {
  await server.close();
});

const sentRow = (over = {}) => ({
  id: 9, account_id: 3, item_id: null, kind: "reply", origin: "console", composed_by: "person",
  instruction: null, in_reply_to: null, original_uid: 42, original_folder: "INBOX",
  original_uidvalidity: 7, to_addrs: ["shop@example.test"], cc_addrs: ["boss@example.test"],
  bcc_addrs: [], subject: "Re: Your invoice", text: null, body_excerpt: "Thanks, I will pay it.",
  body_chars: 400, message_id: "<reply@example.test>", status: "sent", error: null,
  saved_to_sent: true, model_name: null, latency_ms: null, created_by: "me",
  created_at: "2026-12-19T11:00:00Z", ...over,
});

describe("the Sent tab calls the read API and renders the 04 §4.4 columns", () => {
  it("wires the real Sent page into main.tsx, replacing the placeholder", () => {
    const main = read("src/main.tsx");
    assert.match(main, /import \{ SentPage \} from "\.\/pages\/mail-triage\/sent"/);
    assert.match(main, /case "mailtriage\.sent": return <SentPage request=\{api\} errors=\{errors\} \/>/);
    assert.doesNotMatch(main, /SentPlaceholder/);
    assert.match(main, /import \{ MailTriageActivityPage \} from "\.\/pages\/mail-triage\/activity"/);
  });

  it("fetches GET /mail/sent?limit=50 and Load more pages with before_id", () => {
    assert.equal(view.SENT_PAGE_SIZE, 50);
    const source = read("src/pages/mail-triage/sent.tsx");
    assert.match(source, /request<MailSent\[\]>\(`\/mail\/sent\$\{query\(\{ limit: SENT_PAGE_SIZE \}\)\}`\)/);
    assert.match(source, /request<MailSent\[\]>\(`\/mail\/sent\$\{query\(\{ limit: SENT_PAGE_SIZE, before_id: last \}\)\}`\)/);
    assert.match(source, /rows\[rows\.length - 1\]\.id/);
    assert.match(source, /setHasMore\(list\.length === SENT_PAGE_SIZE\)/);
    assert.match(source, /<Page title="Mail"/);
    assert.match(source, /<MailTriageFrame active="sent"/);
    assert.match(source, /<HexLoader label="Loading the sent mail"/);
    assert.match(source, /Could not load the sent mail: \{error\}/);
    assert.match(source, /empty="No mail has been sent yet\."/);
    assert.match(source, /<div className="mail-workspace mail-sent-workspace">/);
    assert.match(source, /<section className="mail-panel mail-sent-panel"/);
    assert.match(source, /<aside className="mail-sent-detail"/);
    assert.match(source, /className="mail-sent-table"/);
    assert.doesNotMatch(source, /TODO\(design\)/);
    assert.doesNotMatch(source, /dangerouslySetInnerHTML/);
  });

  it("labels kinds, origins, composers, statuses and 03 §3.7 errors", () => {
    assert.equal(view.sentKindLabel("reply"), "Reply");
    assert.equal(view.sentKindLabel("reply_all"), "Reply all");
    assert.equal(view.sentKindLabel("forward"), "Forward");
    assert.equal(view.sentKindLabel("new"), "New mail");
    assert.equal(view.sentKindLabel("weird"), "weird");
    assert.equal(view.sentOriginLabel("console"), "Console");
    assert.equal(view.sentOriginLabel("android"), "Android");
    assert.equal(view.sentOriginLabel("matrix"), "Matrix");
    assert.equal(view.sentOriginLabel("chat"), "Chat");
    assert.equal(view.sentOriginLabel("voice"), "Voice");
    assert.equal(view.sentComposedBy("person"), "Person");
    assert.equal(view.sentComposedBy("postmaster"), "Postmaster");
    assert.equal(view.sentStatusLabel("sent"), "Sent");
    assert.equal(view.sentStatusLabel("failed"), "Failed");
    assert.equal(view.sentStatusLabel("refused"), "Refused");
    assert.equal(view.sentStatusTone("sent"), "ok");
    assert.equal(view.sentStatusTone("failed"), "bad");
    assert.equal(view.sentStatusTone("refused"), "warn");
    assert.equal(view.sentErrorText("smtp_timeout"), "The mail server could not send this message.");
    assert.equal(view.sentErrorText("custom_code"), "custom_code");
    assert.equal(view.sentErrorText(null), null);
    assert.equal(view.sentWhen(null), "—");
    assert.equal(view.sentWhen("not a date"), "not a date");
    assert.equal(view.sentLine(sentRow()), "shop@example.test, cc boss@example.test");
  });

  it("renders the table with when, to, subject, kind, origin, composed by, status and saved", () => {
    const html = renderToStaticMarkup(createElement(sent.SentTable, {
      rows: [
        sentRow(),
        sentRow({ id: 8, kind: "forward", origin: "android", composed_by: "postmaster",
          subject: "Fwd: Invoice", to_addrs: [], cc_addrs: [], status: "failed", error: "smtp_timeout",
          saved_to_sent: false }),
      ],
    }));
    for (const header of ["When", "To", "Subject", "Kind", "Origin", "Composed by", "Status", "Saved to Sent"]) {
      assert.ok(html.includes(`>${header}</th>`), `column ${header}`);
    }
    assert.match(html, /shop@example\.test, cc boss@example\.test/);
    assert.match(html, /Re: Your invoice/);
    assert.match(html, /Reply/);
    assert.match(html, /Console/);
    assert.match(html, /Person/);
    assert.match(html, /Saved/);
    assert.match(html, />Yes</);
    assert.match(html, /Fwd: Invoice/);
    assert.match(html, /Forward/);
    assert.match(html, /Android/);
    assert.match(html, /Postmaster/);
    assert.match(html, /Failed/);
    assert.match(html, /The mail server could not send this message\./);
    assert.match(html, />No</);
  });

  it("opens a detail card with the excerpt and only Postmaster's instruction", () => {
    const postmaster = sentRow({
      composed_by: "postmaster", instruction: "Tell them I paid on Friday.", body_excerpt: "Paid Friday.",
    });
    const html = renderToStaticMarkup(createElement(sent.SentDetail, { row: postmaster }));
    assert.match(html, /Paid Friday\./);
    assert.match(html, /Instruction/);
    assert.match(html, /Tell them I paid on Friday\./);
    assert.match(html, /<dt>To<\/dt><dd>shop@example\.test, cc boss@example\.test<\/dd>/);
    assert.match(html, /<dt>Composed by<\/dt><dd>Postmaster<\/dd>/);
    assert.match(html, /<dt>Saved to Sent<\/dt><dd>Yes<\/dd>/);
    assert.match(html, /<pre class="mail-text"/);
    assert.match(html, /class="card mail-detail-card"/);
    assert.match(html, /class="mail-detail-section"/);

    const person = sentRow({ composed_by: "person", instruction: "must not show", body_excerpt: null });
    const plain = renderToStaticMarkup(createElement(sent.SentDetail, { row: person }));
    assert.match(plain, /No excerpt/);
    assert.doesNotMatch(plain, /must not show/);
    assert.doesNotMatch(plain, />Instruction</);
    assert.match(plain, /<dt>Composed by<\/dt><dd>Person<\/dd>/);

    const failed = renderToStaticMarkup(createElement(sent.SentDetail, {
      row: sentRow({ status: "refused", error: "smtp_refused_recipient", saved_to_sent: false }),
    }));
    assert.match(failed, /Refused/);
    assert.match(failed, /The mail server refused one of the addresses\./);
    assert.match(failed, /<dt>Saved to Sent<\/dt><dd>No<\/dd>/);
  });

  it("starts in a loader and never renders mail as markup", () => {
    const html = renderToStaticMarkup(createElement(sent.SentPage, {
      request: pending, errors: () => {},
    }));
    assert.match(html, /<h1>Mail<\/h1>/);
    assert.match(html, /class="hex-loader"/);
    assert.match(html, /Loading the sent mail/);
    assert.match(html, /href="#\/mail\/sent"[^>]*aria-current="page"|aria-current="page"[^>]*>Sent</);
    assert.doesNotMatch(read("src/pages/mail-triage/sent.tsx"), /dangerouslySetInnerHTML/);
  });
});

describe("the IMAP account form's outgoing server fields (04 §4.5, 02 §2.2)", () => {
  const baseAccount = (over = {}) => ({
    id: 3, person_key: "p1", kind: "imap", label: "Home mail", config: {
      host: "imap.example.test", port: 993, ssl: true, username: "me@example.test", folder: "INBOX",
      smtp_host: "smtp.example.test", smtp_port: 587, smtp_security: "starttls",
      from_address: "me@example.test", from_name: "Me", sent_folder: "Sent Items",
    },
    configured: true, enabled: true, verified_at: null,
    created_at: "2026-12-01T00:00:00Z", updated_at: "2026-12-01T00:00:00Z", ...over,
  });

  it("shows the outgoing server fields for the imap kind only", () => {
    const source = read("src/pages/connections/accounts.tsx");
    for (const label of ["Outgoing server (SMTP)", "SMTP port", "SMTP security", "From address",
      "From name", "Sent folder"]) {
      assert.ok(source.includes(`label="${label}"`), label);
    }
    for (const hint of ["Defaults to the user name when it is a mail address",
      "Optional; blank discovers the Sent folder. The Test button also checks the outgoing server when set."]) {
      assert.ok(source.includes(hint), hint);
    }
    assert.match(source, /draft\.kind === "imap" && <>[\s\S]*Outgoing server \(SMTP\)[\s\S]*Sent folder/);
    assert.match(source, /\{ value: "ssl", label: "SSL\/TLS" \}, \{ value: "starttls", label: "STARTTLS" \}/);
    const html = renderToStaticMarkup(createElement(accounts.AccountsPage, {
      request: pending, errors: () => {},
    }));
    assert.match(html, /Outgoing server \(SMTP\)/);
    assert.match(html, /SMTP port/);
    assert.match(html, /SMTP security/);
    assert.match(html, /From address/);
    assert.match(html, /From name/);
    assert.match(html, /Sent folder/);
  });

  it("maps the draft to and from the imap config keys", () => {
    const draft = accounts.draftOf(baseAccount());
    assert.equal(draft.smtpHost, "smtp.example.test");
    assert.equal(draft.smtpPort, "587");
    assert.equal(draft.smtpSecurity, "starttls");
    assert.equal(draft.fromAddress, "me@example.test");
    assert.equal(draft.fromName, "Me");
    assert.equal(draft.sentFolder, "Sent Items");
    const config = accounts.configOf(draft);
    assert.equal(config.smtp_host, "smtp.example.test");
    assert.equal(config.smtp_port, 587, "the port is stored as a number");
    assert.equal(config.smtp_security, "starttls");
    assert.equal(config.from_address, "me@example.test");
    assert.equal(config.from_name, "Me");
    assert.equal(config.sent_folder, "Sent Items");

    // Omitted when blank, so no stray keys are stored.
    const cleared = accounts.configOf({
      ...accounts.blank, label: "Mail", host: "imap.example.test", username: "me",
    });
    for (const key of ["smtp_host", "smtp_port", "smtp_security", "from_address", "from_name", "sent_folder"]) {
      assert.equal(key in cleared, false, key);
    }
    // Non-imap kinds ignore the imap draft fields.
    const caldav = accounts.configOf({
      ...accounts.blank, kind: "caldav", url: "https://cal.example.test", smtpHost: "smtp.example.test",
      smtpPort: "587", fromAddress: "me@example.test", fromName: "Me", sentFolder: "Sent",
    });
    for (const key of ["smtp_host", "smtp_port", "smtp_security", "from_address", "from_name", "sent_folder"]) {
      assert.equal(key in caldav, false, key);
    }
  });

  it("always uses TLS on port 993, which is also the default port", () => {
    const plain = { ...accounts.blank, label: "Mail", host: "imap.example.test", username: "me", ssl: false };
    for (const port of ["", " ", "993", " 993 "]) {
      assert.equal(accounts.tlsRequired({ port }), true, `port "${port}"`);
      assert.equal(accounts.configOf({ ...plain, port }).ssl, true, `port "${port}"`);
    }
    assert.equal(accounts.tlsRequired({ port: "143" }), false);
    assert.equal(accounts.configOf({ ...plain, port: "143" }).ssl, false, "another port keeps the choice");
  });

  it("loads existing values on edit and validates the SMTP fields leniently", () => {
    const account = baseAccount();
    const draft = accounts.draftOf(account);
    assert.equal(draft.label, account.label);
    assert.equal(draft.smtpSecurity, "starttls");
    const sslOnly = accounts.draftOf(baseAccount({ config: { ...account.config, smtp_security: "ssl" } }));
    assert.equal(sslOnly.smtpSecurity, "ssl");
    const nonImap = accounts.draftOf(baseAccount({
      kind: "caldav", config: { url: "https://cal.example.test", smtp_host: "smtp.example.test" },
    }));
    assert.equal(nonImap.smtpHost, "");
    assert.equal(nonImap.sentFolder, "");

    const good = { ...accounts.blank, label: "Mail", host: "imap.example.test", username: "me",
      smtpHost: "smtp.example.test", smtpPort: "465", smtpSecurity: "ssl",
      fromAddress: "me@example.test", fromName: "Me", sentFolder: "Sent" };
    assert.equal(accounts.validateAccountDraft(good), null);
    assert.match(accounts.validateAccountDraft({ ...good, smtpPort: "70000" }),
      /SMTP port must be a whole number between 1 and 65535/);
    assert.match(accounts.validateAccountDraft({ ...good, smtpPort: "abc" }),
      /SMTP port must be a whole number between 1 and 65535/);
    assert.match(accounts.validateAccountDraft({ ...good, fromAddress: "not an address" }),
      /From address must be one plain mail address/);
    assert.match(accounts.validateAccountDraft({ ...good, fromAddress: "me@example.test\nBcc: x@y.test" }),
      /From address must be one line/);
    assert.equal(accounts.validateAccountDraft({ ...good, smtpHost: "", smtpPort: "", fromAddress: "" }), null,
      "SMTP fields stay optional");
    const source = read("src/pages/connections/accounts.tsx");
    assert.match(source, /const problem = validateAccountDraft\(draft\);/);
    assert.match(source, /setStatus\(\{ tone: "error", text: problem \}\);/);
    assert.match(source, /<StatusMessage|status && <StatusMessage/);
  });
});
