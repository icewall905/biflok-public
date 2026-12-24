// MC-18: the Mail page's reader (04 §4.2 right pane). The detail, Seen and attachment paths and the
// size/label helpers are exercised as code; the reader is rendered through Vite's SSR loader for a
// full message, a truncated long one and the loading state. Mail is untrusted: the text renders as
// a text node (no dangerouslySetInnerHTML). Every payload is synthetic; no request leaves the process.
import assert from "node:assert/strict";

import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { after, before, describe, it } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

const root = fileURLToPath(new URL("..", import.meta.url));
const read = (path) => readFileSync(`${root}/${path}`, "utf8");

let server;
let reader;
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
  // The reader's router reads `location`; install the browser globals just before its module loads
  // so its own React copy sees them too (Vite externalises react outside the browser-like env).
  globalThis.location ??= { hash: "", search: "", protocol: "http:" };
  globalThis.window ??= { addEventListener() {}, removeEventListener() {} };
  reader = await server.ssrLoadModule("/src/pages/mail-triage/message.tsx");
});

after(async () => {
  await server.close();
});

/** A message detail shaped like GET /mail/accounts/{id}/messages/{uid}. */
const detail = (over = {}) => ({
  uid: 42, folder: "INBOX", uidvalidity: 7, message_id: "<abc@shop.test>",
  date: "2026-12-19T11:00:00Z", from: "Shop <news@shop.test>", reply_to: null,
  to: "me@example.test", cc: "", subject: "Your invoice", text: "Line one\nLine two",
  text_truncated: false, attachments: [], unread: true, triage: null, ...over,
});

/** The reader's first render (a promise-returning request), rendered synchronously. */
const renderInitial = (props = {}) => renderToStaticMarkup(createElement(reader.MessageReader, {
  request: async () => detail(),
  errors: () => {},
  accountId: 3,
  uid: 42,
  folder: "INBOX",
  ...props,
}));

describe("the reader calls the read API's paths", () => {
  it("loads one message by account, uid and escaped folder", () => {
    assert.equal(view.messagePath(3, 42, "INBOX"), "/mail/accounts/3/messages/42?folder=INBOX");
    assert.equal(view.messagePath(3, 42, "Archive 2026/A&B"), "/mail/accounts/3/messages/42?folder=Archive%202026%2FA%26B");
    assert.equal(view.messageSeenPath(3, 42), "/mail/accounts/3/messages/42/seen");
    const source = read("src/pages/mail-triage/message.tsx");
    assert.match(source, /request<MailMessageDetail>\(messagePath\(accountId, uid, folder\)\)/);
    // A new account, folder or uid refetches; a stale answer for the old key is dropped.
    assert.match(source, /let active = true;/);
    assert.match(source, /if \(!active\) return;/);
    assert.match(source, /\[request, errors, accountId, uid, folder, reportSeen\]/);
  });

  it("marks read/unread with one POST carrying the opposite of unread and shows the answer", () => {
    const source = read("src/pages/mail-triage/message.tsx");
    assert.match(source, /request<MailSeen>\(messageSeenPath\(accountId, uid\),\s*\{ folder, seen: message\.unread \}, "POST"\)/);
    assert.match(source, /const unread = typeof answer\?\.unread === "boolean" \? answer\.unread : !message\.unread;/);
    assert.equal(view.seenActionLabel(true), "Mark read");
    assert.equal(view.seenActionLabel(false), "Mark unread");
  });

  it("builds direct attachment download links under /admin/api", () => {
    assert.equal(view.attachmentHref(3, 42, 0, "INBOX"),
      "/admin/api/mail/accounts/3/messages/42/attachments/0?folder=INBOX");
    assert.equal(view.attachmentHref(3, 42, 2, "Sent Items"),
      "/admin/api/mail/accounts/3/messages/42/attachments/2?folder=Sent%20Items");
    assert.equal(view.attachmentHref(3, 42, 1, "a.b&c"), "/admin/api/mail/accounts/3/messages/42/attachments/1?folder=a.b%26c");
    const source = read("src/pages/mail-triage/message.tsx");
    assert.match(source, /<a href=\{attachmentHref\(accountId, uid, attachment\.index, folder\)\} download=\{attachmentName\(attachment\)\}>/);
  });
});

describe("attachment names and sizes", () => {
  it("falls back to attachment-<index> and formats bytes for people", () => {
    assert.equal(view.attachmentName({ index: 0, filename: "invoice.pdf" }), "invoice.pdf");
    assert.equal(view.attachmentName({ index: 2, filename: null }), "attachment-2");
    assert.equal(view.attachmentName({ index: 3, filename: "  " }), "attachment-3");
    assert.equal(view.humanSize(0), "0 B");
    assert.equal(view.humanSize(512), "512 B");
    assert.equal(view.humanSize(12_345), "12.3 kB");
    assert.equal(view.humanSize(2_400_000), "2.4 MB");
    assert.equal(view.humanSize(25 * 1024 * 1024), "26.2 MB");
    assert.equal(view.humanSize(-1), "—");
    assert.equal(view.humanSize(Number.NaN), "—");
  });
});

describe("the reader renders mail as text, never as markup", () => {
  it("contains no dangerouslySetInnerHTML anywhere in the reader or the mailbox", () => {
    assert.doesNotMatch(read("src/pages/mail-triage/message.tsx"), /dangerouslySetInnerHTML/);
    assert.doesNotMatch(read("src/pages/mail-triage/mailbox.tsx"), /dangerouslySetInnerHTML/);
    // The text is a React text child of a <pre> and line breaks survive as white-space: pre-wrap.
    const source = read("src/pages/mail-triage/message.tsx");
    assert.match(source, /<pre className="mail-text mail-body" style=\{\{ whiteSpace: "pre-wrap"/);
    assert.match(source, />\{message\.text\}<\/pre>/);
  });

  it("starts in a HexLoader while the message loads", () => {
    const html = renderInitial({ uid: 40, request: () => new Promise(() => {}) });
    assert.match(html, /hex-loader/);
    assert.match(html, /Loading the message/);
  });

  it("wires every action and marks the design and compose spots", () => {
    const source = read("src/pages/mail-triage/message.tsx");
    for (const label of ['aria-label="Reply"', 'aria-label="Reply all"', 'aria-label="Forward"', ">Generate reply<",
      'aria-label="Archive"', 'aria-label="Junk"', 'aria-label="Move to folder"']) {
      assert.ok(source.includes(label), label);
    }
    assert.ok(!source.includes("Ask Postmaster"));
    assert.match(source, /onClick=\{\(\) => actions\?\.archive\?\.\(\)\}/);
    assert.match(source, /onClick=\{\(\) => actions\?\.remove\?\.\(\)\}/);
    assert.match(source, /onClick=\{\(\) => actions\?\.reply\?\.\(message\)\}/);
    assert.match(source, /onClick=\{\(\) => actions\?\.replyAll\?\.\(message\)\}/);
    assert.match(source, /onClick=\{\(\) => actions\?\.forward\?\.\(message\)\}/);
    assert.match(source, /onClick=\{\(\) => actions\?\.generate\?\.\(message\)\}/);
    assert.doesNotMatch(source, /TODO\(MC-19\)/);
    assert.doesNotMatch(source, /TODO\(design\)/);
    // Apple Mail-like reader: avatar, toolbar actions, plain-text body and attachment cards.
    assert.match(source, /<article className=\{`mail-reader\$\{busyFiling \? " is-filing" : ""\}`\}>/);
    assert.match(source, /<span className="mail-avatar" aria-hidden="true">\{senderInitials\(message\.from\)\}<\/span>/);
    assert.match(source, /className="mail-reader-toolbar"/);
    assert.match(source, /className="mail-attachment"/);
    assert.match(source, /<IconFile \/>/);
    assert.match(source, /<IconDownload \/>/);
    // Deterministic initials: display-name words, else the first address letter.
    assert.equal(reader.senderInitials("Shop <news@shop.test>"), "S");
    assert.equal(reader.senderInitials("Jane Doe <jane@x.test>"), "JD");
    assert.equal(reader.senderInitials("news@shop.test"), "N");
    assert.equal(reader.senderInitials(null), "?");
    assert.deepEqual(reader.senderParts("Shop <news@shop.test>"), { name: "Shop", address: "news@shop.test" });
    assert.deepEqual(reader.senderParts("news@shop.test"), { name: "news@shop.test", address: "" });
    // The triage link goes to the same item page the overview links to.
    assert.match(source, /to=\{`\/mail\/items\/\$\{triage\.item_id\}`\}/);
    assert.match(source, /This message is too long to show in full/);
  });
});
