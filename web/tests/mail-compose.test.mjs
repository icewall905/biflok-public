// MC-19: the Mail page's compose form and the Ask Postmaster panel (04 §4.3). The paths, limits,
// address parsing, POST bodies and 03 §3.7 error words are helpers in lib/mail-triage-view.ts and
// are exercised as code; the panes' initial states are rendered through Vite's SSR loader; the
// request wiring, read-only recipients, send success/error and Ask Postmaster behaviour are
// asserted against the source. A reply never sends to/cc/bcc (D4); mail and quoted text are
// untrusted React text (no dangerouslySetInnerHTML). Every payload is synthetic; no network.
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
let view;
let compose;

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
  globalThis.location ??= { hash: "", search: "", protocol: "http:" };
  globalThis.window ??= { addEventListener() {}, removeEventListener() {} };
  compose = await server.ssrLoadModule("/src/pages/mail-triage/compose.tsx");
});

after(async () => {
  await server.close();
});

const pending = () => new Promise(() => {});

describe("the compose pane renders its initial states", () => {
  it("renders the new-mail form with typed recipient fields, subject and text", () => {
    const html = renderToStaticMarkup(createElement(compose.ComposeForm, {
      request: pending,
      target: { kind: "new", accountId: 3, folder: null, uid: null },
      onClose: () => {},
    }));
    assert.match(html, /New mail/);
    for (const label of ["To", "Cc", "Bcc", "Subject", "Text"]) {
      assert.match(html, new RegExp(label), label);
    }
    assert.match(html, /<button[^>]*>Send<\/button>/);
    assert.match(html, /<button[^>]*>Discard<\/button>/);
    assert.match(html, /class="mail-compose"/);
    assert.match(html, /class="mail-compose-head"/);
    assert.match(html, /class="mail-compose-fields"/);
    assert.match(html, /aria-label="Close compose"/);
  });

  it("starts a reply in a loader until the server's recipients arrive", () => {
    const html = renderToStaticMarkup(createElement(compose.ComposeForm, {
      request: pending,
      target: { kind: "reply", accountId: 3, folder: "INBOX", uid: 42 },
      onClose: () => {},
    }));
    assert.match(html, /hex-loader/);
    assert.match(html, /Loading the reply/);
    const source = read("src/pages/mail-triage/compose.tsx");
    assert.match(source, /replyPreviewPath\(accountId, uid, folder, kind === "reply_all"\)/);
    assert.match(source, /<dt>To<\/dt><dd>\{preview\?\.to\.length \? preview\.to\.join\(", "\) : "—"\}<\/dd>/);
    assert.match(source, /<dt>Cc<\/dt><dd>\{preview\.cc\.join\(", "\)\}<\/dd>/);
    // The quoted original renders as text inside a <pre>, never as markup.
    assert.match(source, /\{preview\.quoted\}<\/pre>/);
    assert.doesNotMatch(source, /dangerouslySetInnerHTML/);
  });

  it("offers Postmaster's draft on a reply, not on a new mail", () => {
    const html = renderToStaticMarkup(createElement(compose.ComposeForm, {
      request: pending, target: { kind: "new", accountId: 3, folder: null, uid: null }, onClose: () => {},
    }));
    assert.doesNotMatch(html, /Generate reply/);
    assert.equal(compose.AskPostmasterForm, undefined);
    const source = read("src/pages/mail-triage/compose.tsx");
    assert.match(source, /\{reply && <section className=\{`mail-assist/);
  });
});

describe("compose paths, titles and limits", () => {
  it("builds the reply preview, preferences, send and ask paths", () => {
    assert.equal(view.replyPreviewPath(3, 42, "INBOX", false),
      "/mail/accounts/3/messages/42/reply-preview?folder=INBOX&all=false");
    assert.equal(view.replyPreviewPath(3, 42, "Archive 2026/A&B", true),
      "/mail/accounts/3/messages/42/reply-preview?folder=Archive%202026%2FA%26B&all=true");
    assert.equal(view.PREFERENCES_PATH, "/mail/preferences");
    assert.equal(view.sendPath(3), "/mail/accounts/3/send");
    assert.equal(view.askPath(3, 42), "/mail/accounts/3/messages/42/ask-postmaster");
    assert.equal(view.draftReplyPath(3, 42), "/mail/accounts/3/messages/42/draft-reply");
    assert.equal(view.movePath(3, 42), "/mail/accounts/3/messages/42/move");
    assert.equal(view.deletePath(3, 42), "/mail/accounts/3/messages/42/delete");
    assert.equal(view.composeTitle("reply"), "Reply");
    assert.equal(view.composeTitle("reply_all"), "Reply all");
    assert.equal(view.composeTitle("forward"), "Forward");
    assert.equal(view.composeTitle("new"), "New mail");
    assert.equal(view.isReplyKind("reply"), true);
    assert.equal(view.isReplyKind("reply_all"), true);
    assert.equal(view.isReplyKind("forward"), false);
    assert.equal(view.isReplyKind("new"), false);
  });

  it("mirrors the server's limits", () => {
    assert.deepEqual(
      [view.COMPOSE_MAX_ADDRESSES, view.COMPOSE_MAX_TEXT, view.COMPOSE_MAX_SUBJECT, view.ASK_MAX_INSTRUCTION],
      [20, 20_000, 300, 1_000]);
  });
});

describe("the POST /send body: a reply never names a recipient (D4)", () => {
  it("sends kind, folder, uid, subject and text only for reply and reply_all", () => {
    for (const kind of ["reply", "reply_all"]) {
      const answer = view.composeBody({
        kind, folder: "INBOX", uid: 42, to: "typed@x.test", cc: "cc@x.test", bcc: "bcc@x.test",
        subject: "Re: Your invoice", text: "Thanks.",
      });
      assert.ok(answer.body, JSON.stringify(answer));
      assert.deepEqual(answer.body, {
        kind, folder: "INBOX", uid: 42, subject: "Re: Your invoice", text: "Thanks.",
      });
      for (const key of ["to", "cc", "bcc"]) assert.equal(key in answer.body, false, key);
    }
    // A blank subject is left out; a reply without folder/uid is refused.
    const reply = view.composeBody({ kind: "reply", folder: "INBOX", uid: 7, subject: "  ", text: "ok" });
    assert.equal("subject" in reply.body, false);
    assert.match(view.composeBody({ kind: "reply", folder: "", uid: 7, subject: "", text: "ok" }).errors.join(" "),
      /names no mail to answer/);
  });

  it("never posts recipients for a reply: the form calls composeBody and POSTs its body", () => {
    const source = read("src/pages/mail-triage/compose.tsx");
    assert.match(source, /const reply = isReplyKind\(kind\);/);
    assert.match(source, /const checked = composeBody\(\{\s*kind, folder: folder \?\? undefined, uid: uid \?\? undefined, to, cc, bcc, subject, text,\s*\}\);/);
    assert.match(source, /request<MailSent>\(path, body, "POST"\)/);
    assert.match(source, /const answer = await post\(sendPath\(accountId\), body, "error"\);/);
    // Typed recipient fields exist only in the non-reply branch.
    const nonReply = source.slice(source.indexOf(": <div className=\"mail-compose-fields\">"));
    assert.match(nonReply, /value=\{to\}/);
    assert.match(nonReply, /value=\{cc\}/);
    assert.match(nonReply, /value=\{bcc\}/);
    const replyBranch = source.slice(source.indexOf("reply\n        ? <dl"), source.indexOf(": <div className=\"mail-compose-fields\">"));
    assert.doesNotMatch(replyBranch, /value=\{to\}|value=\{cc\}|value=\{bcc\}/);
    assert.match(replyBranch, /<dl className="mail-headers mail-recipients">/);
  });

  it("sends the typed arrays for forward and new, dropping empty cc/bcc and a blank subject", () => {
    const forward = view.composeBody({
      kind: "forward", folder: "INBOX", uid: 42, to: "a@x.test, B <b@x.test>", cc: "", bcc: "c@x.test",
      subject: "", text: "See below.\n",
    });
    assert.deepEqual(forward.body, {
      kind: "forward", folder: "INBOX", uid: 42, to: ["a@x.test", "b@x.test"], bcc: ["c@x.test"], text: "See below.\n",
    });
    const fresh = view.composeBody({ kind: "new", to: "one@x.test", cc: "two@x.test", subject: "Hello", text: "Hi" });
    assert.deepEqual(fresh.body, { kind: "new", to: ["one@x.test"], cc: ["two@x.test"], subject: "Hello", text: "Hi" });
  });

  it("names a malformed address and refuses a new mail without a subject", () => {
    const bad = view.composeBody({ kind: "new", to: "not an address", subject: "Hi", text: "x" });
    assert.match(bad.errors.join(" "), /"not an address" is not a mail address/);
    const blank = view.composeBody({ kind: "new", to: "a@x.test", subject: "  ", text: "x" });
    assert.match(blank.errors.join(" "), /needs a subject/);
    const none = view.composeBody({ kind: "forward", folder: "INBOX", uid: 1, to: "", subject: "", text: "x" });
    assert.match(none.errors.join(" "), /at least one address in To/);
    const noOriginal = view.composeBody({ kind: "forward", folder: "", to: "a@x.test", subject: "", text: "x" });
    assert.match(noOriginal.errors.join(" "), /names no mail to send/);
  });

  it("enforces 20 addresses, 20 000 text characters and a 300-character subject", () => {
    const addresses = Array.from({ length: 21 }, (_, i) => `a${i}@x.test`).join(", ");
    assert.match(view.composeBody({ kind: "new", to: addresses, subject: "Hi", text: "x" }).errors.join(" "),
      /At most 20 addresses/);
    assert.match(view.composeBody({ kind: "new", to: "a@x.test", subject: "Hi", text: "x".repeat(20_001) }).errors.join(" "),
      /longer than 20000/);
    assert.match(view.composeBody({ kind: "new", to: "a@x.test", subject: "s".repeat(301), text: "x" }).errors.join(" "),
      /longer than 300/);
    assert.match(view.composeBody({ kind: "new", to: "a@x.test", subject: "Two\nlines", text: "x" }).errors.join(" "),
      /must be one line/);
    const ok = view.composeBody({ kind: "new", to: "a@x.test", subject: "s".repeat(300), text: "x".repeat(20_000) });
    assert.ok(ok.body);
  });

  it("parses comma-separated addresses, keeps display names as the bare address and drops duplicates", () => {
    assert.deepEqual(view.parseAddresses(" a@x.test, B <b@x.test> ,a@X.test, "),
      { addresses: ["a@x.test", "b@x.test"], errors: [] });
    // A comma inside a quoted display name is split (the field is comma-separated), so both
    // halves are refused as malformed — never silently mis-addressed.
    const quoted = view.parseAddresses('"Doe, Jane" <jane@x.test>');
    assert.equal(quoted.addresses.length, 0);
    assert.equal(quoted.errors.length, 2);
    assert.ok(quoted.errors.every(message => message.includes("is not a mail address")));
    assert.equal(view.parseAddresses("a@x.test b@x.test").errors.length, 1);
  });
});

describe("Ask Postmaster's body and the shared error words", () => {
  it("requires a non-blank instruction of at most 1 000 characters and posts folder/reply_all", () => {
    assert.deepEqual(view.askBody("INBOX", "Tell him I got it", true),
      { body: { folder: "INBOX", instruction: "Tell him I got it", reply_all: true } });
    assert.deepEqual(view.askBody("Archive", "Svar kort", false),
      { body: { folder: "Archive", instruction: "Svar kort", reply_all: false } });
    assert.match(view.askBody("INBOX", "  ", false).error, /Tell Postmaster what to say/);
    assert.match(view.askBody("INBOX", "x".repeat(1_001), false).error, /longer than 1000/);
    assert.match(view.askBody("", "Svar", false).error, /names no folder/);
  });

  it("lets the draft guidance be blank, trims it and caps it at 1 000 characters", () => {
    assert.deepEqual(view.draftBody("INBOX", "", false),
      { body: { folder: "INBOX", instruction: "", reply_all: false } });
    assert.deepEqual(view.draftBody("INBOX", "  say yes ", true),
      { body: { folder: "INBOX", instruction: "say yes", reply_all: true } });
    assert.match(view.draftBody("INBOX", "x".repeat(1_001), false).error, /longer than 1000/);
    assert.match(view.draftBody("", "", false).error, /names no folder/);
  });

  it("says where a filed message went", () => {
    assert.equal(view.movedLine({ moved_to: "Archive" }, "archive"), "Archived");
    assert.equal(view.movedLine({ moved_to: "Trash" }, "delete"), "Moved to Trash");
    assert.equal(view.movedLine({ moved_to: "Junk" }, "junk"), "Marked as junk");
    assert.equal(view.movedLine({ moved_to: "Projects" }), "Moved to Projects");
    assert.equal(view.movedLine({ moved_to: null, deleted: true }, "delete"), "Deleted for good");
  });

  it("builds the signature suffix and the Sent-to line", () => {
    assert.equal(view.signatureSuffix(null), "");
    assert.equal(view.signatureSuffix("   "), "");
    assert.equal(view.signatureSuffix("Hugo"), "\n\nHugo");
    assert.equal(view.sentLine({ to_addrs: ["a@x.test"] }), "a@x.test");
    assert.equal(view.sentLine({ to_addrs: ["a@x.test"], cc_addrs: ["b@x.test", "c@x.test"] }),
      "a@x.test, cc b@x.test, c@x.test");
    assert.equal(view.sentLine({ to_addrs: [], cc_addrs: ["b@x.test"] }), "cc b@x.test");
    assert.equal(view.sentLine({}), "(no recipients)");
  });

  it("reads a coded error's detail.code and maps every 03 §3.7 code to its exact words", () => {
    const coded = (code) => Object.assign(new Error("server text"), { detail: { code, message: "x" } });
    assert.equal(view.errorCode(coded("no_reply_address")), "no_reply_address");
    assert.equal(view.errorCode(new Error("plain")), null);
    assert.equal(view.errorCode(undefined), null);
    assert.equal(view.sendErrorMessage(coded("send_disabled")), "Sending mail is switched off on this server.");
    assert.equal(view.sendErrorMessage(coded("smtp_not_configured")),
      "This account has no outgoing mail server. Add it under Settings → Accounts.");
    assert.equal(view.sendErrorMessage(coded("rate_limited")),
      "You have sent a lot of mail in a short time. Try again later.");
    assert.equal(view.sendErrorMessage(coded("no_reply_address")), "This mail has no address to reply to.");
    assert.equal(view.sendErrorMessage(coded("compose_failed")),
      "Postmaster could not write a reply. Try again or write it yourself.");
    assert.equal(view.sendErrorMessage(coded("confirm_permanent")), "x");
    assert.equal(view.sendErrorMessage(coded("smtp_auth_failed")), "The mail server refused the login.");
    assert.equal(view.sendErrorMessage(coded("smtp_refused_recipient")),
      "The mail server refused one of the addresses.");
    for (const code of ["smtp_unreachable", "smtp_timeout", "smtp_tls_failed", "smtp_rejected"]) {
      assert.equal(view.sendErrorMessage(coded(code)), "The mail server could not send this message.", code);
    }
    assert.equal(view.sendErrorMessage(coded("original_gone")), "That mail is no longer in the mailbox.");
    assert.equal(view.sendErrorMessage(new Error("Something else")), "Something else");
    assert.equal(view.sendErrorMessage(undefined), "Biflok is unavailable.");
  });
});

describe("compose behaviour and wiring in the source", () => {
  it("blocks a reply with no reply address and shows the server's message", () => {
    const source = read("src/pages/mail-triage/compose.tsx");
    assert.match(source, /setPreviewError\(sendErrorMessage\(error\)\);/);
    assert.match(source, /setPreviewPhase\(errorCode\(error\) === "no_reply_address" \? "blocked" : "error"\);/);
    assert.match(source, /const blocked = reply && previewPhase !== "ready";/);
    assert.match(source, /disabled=\{blocked \|\| drafting\}/);
    assert.match(source, /<StatusMessage tone="error">\{previewError\}<\/StatusMessage>/);
    assert.match(source, /<StatusMessage tone="error">Could not prepare the reply: \{previewError\}<\/StatusMessage>/);
  });

  it("prefills the signature once and never re-appends it on later edits", () => {
    let draft = { text: "", edited: false };
    draft = compose.applySignatureToDraft(draft, "\n\nHugo");
    assert.equal(draft.text, "\n\nHugo");
    // Editing the prefilled text keeps exactly one signature: the field value is the text.
    draft = compose.applySignatureToDraft(
      { text: `${draft.text}Hello there`, edited: true }, "\n\nHugo");
    assert.equal(draft.text, "\n\nHugoHello there");
    assert.equal(draft.text.split("Hugo").length - 1, 1);
    // Typing before the signature arrives keeps the typing and takes no late signature.
    const typedFirst = compose.applySignatureToDraft({ text: "Hi", edited: true }, "\n\nHugo");
    assert.equal(typedFirst.text, "Hi");
    const source = read("src/pages/mail-triage/compose.tsx");
    assert.match(source, /function changeText\(value: string\) \{\s*draft\.current = \{ text: value, edited: true \};\s*setText\(value\);\s*\}/);
    assert.doesNotMatch(source, /setText\(value \+ signature\.current\)/);
    assert.match(source, /request<MailPreferences>\(PREFERENCES_PATH\)/);
    assert.match(source, /signatureSuffix\(value\?\.signature\)/);
    assert.match(source, /applySignatureToDraft\(draft\.current, signatureSuffix\(value\?\.signature\)\)/);
    assert.match(source, /setText\(next\.text\)/);
  });

  it("shows Sent to / Not saved to Sent and the sent text after a send", () => {
    const source = read("src/pages/mail-triage/compose.tsx");
    assert.match(source, /Sent to \{sentLine\(sentNow\)\}/);
    assert.match(source, /!sentNow\.saved_to_sent && <StatusMessage tone="warn">Not saved to Sent<\/StatusMessage>/);
    assert.match(source, /<pre[^>]*>\{sentNow\.text\}<\/pre>/);
    assert.match(source, /setFormError\(answer\.error\)/);
    assert.match(source, /<StatusMessage tone="error">\{formError\}<\/StatusMessage>/);
  });

  it("puts Postmaster's draft in the editor and asks before sending it", () => {
    const source = read("src/pages/mail-triage/compose.tsx");
    assert.match(source, /const checked = draftBody\(folder, words, kind === "reply_all"\);/);
    assert.match(source, /request<DraftReply>\(draftReplyPath\(accountId, uid\), checked\.body, "POST"\)/);
    assert.match(source, /setGenerated\(true\);/);
    // A Postmaster-written text is never sent on one click.
    assert.match(source, /if \(generated\) \{ setConfirming\(true\); return; \}/);
    assert.match(source, /role="alertdialog"/);
    assert.match(source, />Send now<\/button>/);
    assert.match(source, /const answer = await post\(sendPath\(accountId\), body, "error"\);/);
    assert.doesNotMatch(source, /askPath/);
    assert.doesNotMatch(source, /Ask Postmaster/);
  });

  it("opens the compose pane from the reader's buttons and New mail", () => {
    const mailbox = read("src/pages/mail-triage/mailbox.tsx");
    for (const mode of ["reply", "reply_all", "forward"]) {
      const key = mode === "reply_all" ? "replyAll" : mode;
      assert.match(mailbox, new RegExp(`${key}: \\(\\) => setCompose\\(\\{ mode: "${mode}", uid: row\\.uid, folder: selectedFolder \\}\\)`), mode);
    }
    assert.match(mailbox, /generate: \(\) => setCompose\(\{ mode: "reply", uid: row\.uid, folder: selectedFolder, generate: true \}\)/);
    assert.match(mailbox, /className="mail-compose-btn" onClick=\{\(\) => setCompose\(\{ mode: "new" \}\)\}/);
    assert.match(mailbox, /<IconCompose \/><span>New mail<\/span>/);
    assert.match(mailbox, /<ComposeForm key=/);
    assert.doesNotMatch(mailbox, /AskPostmasterForm/);
    assert.match(mailbox, /onClose=\{closeCompose\}/);
    assert.match(mailbox, /function select\(row: MailMessage \| null\) \{\s*setSelected\(row\);\s*setSelectedFolder\(row\?\.folder \?\? ""\);\s*setCompose\(null\);/);
    assert.match(mailbox, /setAccountId\(Number\(value\)\); setCompose\(null\);/);
    assert.match(mailbox, /<section className="mail-reader-pane"/);
    const reader = read("src/pages/mail-triage/message.tsx");
    assert.match(reader, /onClick=\{\(\) => actions\?\.generate\?\.\(message\)\}/);
    assert.match(reader, /<IconSparkle \/><span>Generate reply<\/span>/);
    assert.doesNotMatch(reader, /Ask Postmaster/);
    assert.doesNotMatch(read("src/pages/mail-triage/compose.tsx"), /dangerouslySetInnerHTML/);
  });
});
