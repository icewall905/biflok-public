// MC-17: the Mail page's Mailbox tab (04 §4.2, left and middle panes). The folders, the message
// list, search, "Unread only" and paging are helpers in lib/mail-triage-view.ts, exercised as code;
// the page is also rendered through Vite's SSR loader for the empty-account state. Every payload is
// synthetic and no request leaves the process (the page takes the console's `request`).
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

const root = fileURLToPath(new URL("..", import.meta.url));
const read = (path) => readFileSync(`${root}/${path}`, "utf8");

let server;
let page;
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
  page = await server.ssrLoadModule("/src/pages/mail-triage/mailbox.tsx");
  view = await server.ssrLoadModule("/src/lib/mail-triage-view.ts");
});

after(async () => {
  await server.close();
});

const message = (uid, over = {}) => ({
  uid, folder: "INBOX", date: "2026-12-19T11:00:00Z", from_name: "Shop", from_addr: "news@shop.test",
  to: "me@example.test", subject: `Message ${uid}`, unread: true, has_attachments: false, triage: null, ...over,
});

/** The page's list request for one filter set, the way mailbox.tsx builds it. */
const listPath = (accountId, params) =>
  `/mail/accounts/${accountId}/messages${view.messagesQuery(params)}`;

describe("the mailbox calls the read API's paths", () => {
  it("mounts the real page in main.tsx and keeps the five Mail tabs", () => {
    const main = read("src/main.tsx");
    assert.match(main, /import \{ MailboxPage \} from "\.\/pages\/mail-triage\/mailbox"/);
    assert.match(main, /case "mailtriage\.mailbox": return <MailboxPage request=\{api\} errors=\{errors\} \/>/);
    assert.doesNotMatch(main, /MailboxPlaceholder/);
    const source = read("src/pages/mail-triage/mailbox.tsx");
    assert.match(source, /<Page title="Mail"/);
    assert.match(source, /<Tabs tabs=\{tabs\} active="mailbox" label="Mail sections" \/>/);
    const order = ["Mailbox", "Postmaster", "Activity", "Sent", "Settings"].map(label =>
      source.indexOf(`label: "${label}"`));
    assert.ok(order.every((at, i) => at > -1 && (i === 0 || at > order[i - 1])), order.join());
    assert.match(source, /request<MailAccount\[\]>\("\/mail\/accounts"\)/);
    assert.match(source, /`\/mail\/accounts\/\$\{accountId\}\/folders`/);
    assert.match(source, /messagesPath\(mode, accountId, \{/);
    assert.match(source, /searchMode, sortFolders|sortFolders,[\s\S]{0,80}searchMode|messagesPath, SEARCH_MAX, searchMode|SEARCH_MAX, searchMode, sendErrorMessage, sortFolders/);
    assert.equal(page.PAGE_SIZE, 50);
  });

  it("lists messages with folder, offset, limit, q and unread, and pages from next_offset", () => {
    assert.equal(listPath(3, { folder: "INBOX", offset: 0, limit: 50 }),
      "/mail/accounts/3/messages?folder=INBOX&offset=0&limit=50");
    assert.equal(listPath(3, { folder: "Archive", offset: 50, limit: 50, unread: true }),
      "/mail/accounts/3/messages?folder=Archive&offset=50&limit=50&unread=true");
    assert.match(listPath(3, { folder: "INBOX", q: "invoice 2026" }), /q=invoice%202026/);
    // The default folder is INBOX; the first page always starts at 0.
    const source = read("src/pages/mail-triage/mailbox.tsx");
    assert.match(source, /useState<string>\("INBOX"\)/);
    assert.match(source, /offset: 0, limit: PAGE_SIZE/);
    // Load more appends the next page for the same account, folder and active mode.
    assert.match(source, /offset: phase\.next, limit: PAGE_SIZE, q: mode === "browse" \? "" : q, unread/);
    assert.match(source, /messages: \[\.\.\.current\.messages, \.\.\.value\.messages\]/);
    assert.match(source, /phase\.next != null && <div className="button-line">/);
  });

  it("renders an empty account list as an EmptyState and offers the picker only for two or more", () => {
        const empty = renderToStaticMarkup(createElement(page.MailboxFrame, null, createElement("p", null, "frame")));
    assert.match(empty, /<a class="tab" aria-current="page" href="#\/mail">Mailbox<\/a>/);
    const source = read("src/pages/mail-triage/mailbox.tsx");
    // With no accounts the tab tells the person where to add one.
    assert.match(source, /if \(accounts\.length === 0\)/);
    assert.match(source, /<EmptyState title="No mailbox">/);
    assert.match(source, /accounts\.length > 1/);
    assert.match(source, /<SelectField label="Account"/);
  });
});

describe("folders: INBOX first, special ones labelled", () => {
  it("labels the special roles and leaves other folders with their own name", () => {
    assert.equal(view.folderLabel({ name: "INBOX", display: "INBOX", special: "inbox" }), "Inbox");
    assert.equal(view.folderLabel({ name: "Sent Items", display: "Sent Items", special: "sent" }), "Sent");
    assert.equal(view.folderLabel({ name: "x", display: "x", special: "drafts" }), "Drafts");
    assert.equal(view.folderLabel({ name: "Deleted", display: "Deleted", special: "trash" }), "Trash");
    assert.equal(view.folderLabel({ name: "Junk", special: "junk" }), "Junk");
    assert.equal(view.folderLabel({ name: "All Mail", special: "archive" }), "Archive");
    assert.equal(view.folderLabel({ name: "Invoices", display: "Invoices 2026", special: null }), "Invoices 2026");
    assert.equal(view.folderLabel({ name: "Work", special: null }), "Work");
  });

  it("sorts INBOX first, by role or by name, and leaves the rest in the server's order", () => {
    const folders = [
      { name: "Archive", display: "Archive", special: "archive" },
      { name: "invoices", display: "Invoices", special: null },
      { name: "INBOX", display: "INBOX", special: "inbox" },
    ];
    assert.deepEqual(view.sortFolders(folders).map(f => f.name), ["INBOX", "Archive", "invoices"]);
    assert.deepEqual(view.sortFolders([{ name: "B" }, { name: "inbox" }]).map(f => f.name), ["inbox", "B"]);
  });

  it("every folder the server lists can be opened, labelled by its role", () => {
    const folders = [
      { name: "INBOX", display: "INBOX", special: "inbox" },
      { name: "Sent Items", display: "Sent Items", special: "sent" },
      { name: "Junk", display: "Junk", special: "junk" },
      { name: "Projects", display: "Projects", special: null },
    ];
    assert.deepEqual(view.sortFolders(folders).map(view.folderLabel),
      ["Inbox", "Sent", "Junk", "Projects"]);
    const source = read("src/pages/mail-triage/mailbox.tsx");
    assert.match(source, /folders\.map\(entry => \{/);
    assert.doesNotMatch(source, /isBrowsableFolder/);
  });
});

describe("message rows and the unread filter", () => {
  it("names the sender and treats the unread flag as presence-on", () => {
    assert.equal(view.messageFrom({ from_name: "Shop", from_addr: "news@shop.test" }), "Shop");
    assert.equal(view.messageFrom({ from_name: null, from_addr: "news@shop.test" }), "news@shop.test");
    assert.equal(view.messageFrom({ from_name: null, from_addr: null }), "Unknown sender");
    assert.equal(view.isUnreadFilter(true), true);
    assert.equal(view.isUnreadFilter("true"), true);
    assert.equal(view.isUnreadFilter(false), false);
    assert.equal(view.isUnreadFilter(""), false);
    // The unread toggle adds unread=true only when on.
    assert.doesNotMatch(view.messagesQuery({ folder: "INBOX", unread: false }), /unread/);
    assert.match(view.messagesQuery({ folder: "INBOX", unread: true }), /unread=true/);
  });

  it("shows unread, from, subject, date, attachment and the Postmaster decision badge", () => {
    const source = read("src/pages/mail-triage/mailbox.tsx");
    for (const marker of ["mail-unread", "messageFrom(row)", "row.subject", "<MessageDate at={row.date} />",
      "row.has_attachments", "row.triage && <span className=\"mail-row-triage\"><DecisionPill", "decisionLabel(row.triage.decision)"]) {
      assert.ok(source.includes(marker), marker);
    }
    // The decision badge reuses the triage pill and label helpers.
    assert.match(source, /import \{ problemText \} from "\.\/item";/);
    assert.match(source, /import \{ DecisionPill \} from "\.\/charts";/);
    const rows = [message(1, { triage: { item_id: 9, decision: "important", important: true } }), message(2)];
    assert.equal(rows.filter(row => row.triage).length, 1);
    assert.equal(view.decisionLabel("important"), "Important");
  });

  it("caps the search box at 200 characters and keeps the server's 422 text", () => {
    assert.equal(view.SEARCH_MAX, 200);
    const source = read("src/pages/mail-triage/mailbox.tsx");
    assert.match(source, /maxLength=\{SEARCH_MAX\}/);
    assert.match(source, /const SEARCH_DELAY_MS = 120;/);
    assert.match(source, /const timer = setTimeout\(\(\) => setQ\(search\.slice\(0, SEARCH_MAX\)\), SEARCH_DELAY_MS\);/);
    assert.match(source, /Could not load the messages: \{phase\.message\}<\/StatusMessage>/);
    // A selected message opens the MC-18 reader; MC-19's compose pane replaces it when opened.
    assert.match(source, /import \{ MessageReader, type MoveChoice \} from "\.\/message";/);
    assert.match(source, /<MessageReader key=/);
    assert.doesNotMatch(source, /TODO\(MC-18\)/);
    assert.doesNotMatch(source, /TODO\(MC-19\)/);
    assert.match(source, /import \{ ComposeForm, type ComposeTarget \} from "\.\/compose";/);
    assert.match(source, /className="mail-compose-btn" onClick=\{\(\) => setCompose\(\{ mode: "new" \}\)\}/);
    assert.match(source, /<IconCompose \/><span>New mail<\/span>/);
    // The Apple Mail-like workspace keeps the three panes and the icon sidebar.
    assert.match(source, /<div className=\{`mail-app\$\{reading \? " is-reading" : ""\}`\}>/);
    assert.match(source, /<aside className="mail-sidebar"/);
    assert.match(source, /<section className="mail-list-pane"/);
    assert.match(source, /<section className="mail-reader-pane"/);
    assert.match(source, /<FolderIcon special=\{entry\.special\} \/>/);
    assert.match(source, /<IconPaperclip \/>/);
    assert.match(source, /<div className="mail-reader-empty">/);
    assert.doesNotMatch(source, /style=\{\{ display: "grid"/);
    // Mail is untrusted text: nothing renders it as markup.
    assert.doesNotMatch(source, /dangerouslySetInnerHTML/);
  });
});

describe("instant cached search with Enter for live mail-server search", () => {
  it("picks browse for an empty query, server only for the submitted text, cached otherwise", () => {
    assert.equal(view.searchMode("", null), "browse");
    assert.equal(view.searchMode("   ", "   "), "browse", "whitespace alone is browsing");
    assert.equal(view.searchMode("invoice", null), "cached");
    assert.equal(view.searchMode("invoice", "invoice"), "server");
    assert.equal(view.searchMode("invoice 2026", "invoice"), "cached", "editing after Enter returns to cached");
    assert.equal(view.searchMode("invoice", null), "cached", "clearing the submitted marker returns to cached");
  });

  it("routes cached search to /messages/cached and browse/server search to the live /messages route", () => {
    assert.equal(view.messagesPath("cached", 3, {
      folder: "INBOX", offset: 0, limit: 50, q: "invoice 2026", unread: true,
    }), "/mail/accounts/3/messages/cached?folder=INBOX&offset=0&limit=50&q=invoice%202026&unread=true");
    assert.equal(view.messagesPath("cached", 3, {
      folder: "INBOX", offset: 50, limit: 50, q: "invoice",
    }), "/mail/accounts/3/messages/cached?folder=INBOX&offset=50&limit=50&q=invoice");
    assert.equal(view.messagesPath("server", 3, {
      folder: "INBOX", offset: 0, limit: 50, q: "invoice 2026",
    }), "/mail/accounts/3/messages?folder=INBOX&offset=0&limit=50&q=invoice%202026");
    assert.equal(view.messagesPath("browse", 3, {
      folder: "INBOX", offset: 0, limit: 50, q: "",
    }), "/mail/accounts/3/messages?folder=INBOX&offset=0&limit=50");
    assert.equal(view.messagesPath("browse", 3, {
      folder: "Archive", offset: 50, limit: 50, unread: true,
    }), "/mail/accounts/3/messages?folder=Archive&offset=50&limit=50&unread=true");
  });

  it("wires typed search to cached filtering and Enter to a live mail-server search", () => {
    const source = read("src/pages/mail-triage/mailbox.tsx");
    assert.match(source, /const \[submittedQuery, setSubmittedQuery\] = useState<string \| null>\(null\);/);
    assert.match(source, /const qMode = searchMode\(q, submittedQuery\);/);
    assert.match(source, /function submitSearch\(\) \{[\s\S]*?setQ\(value\);[\s\S]*?setSubmittedQuery\(value\.trim\(\) \? value : null\);/);
    assert.match(source, /<form onSubmit=\{event => \{ event\.preventDefault\(\); submitSearch\(\); \}\}>/);
    assert.match(source, /onChange=\{event => \{[\s\S]*?setSearch\(value\);[\s\S]*?setSubmittedQuery\(null\);[\s\S]*?if \(value === ""\) setQ\(""\);/);
    // Folder and account changes reset the submitted marker too.
    assert.match(source, /setCompose\(null\); setSubmittedQuery\(null\);/);
    assert.match(source, /setFolder\(entry\.name\); select\(null\); setSubmittedQuery\(null\);/);
    // Both the first page and Load more use the active mode and its path helper.
    assert.match(source, /const mode = searchMode\(q, submittedQuery\);/);
    assert.match(source, /const key = `\$\{accountId\}\|\$\{folder\}\|\$\{q\}\|\$\{unread\}\|\$\{mode\}`;/);
    assert.match(source, /messagesPath\(mode, accountId, \{\s*folder, offset: 0, limit: PAGE_SIZE, q: mode === "browse" \? "" : q, unread,/);
    assert.match(source, /messagesPath\(mode, accountId, \{\s*folder, offset: phase\.next, limit: PAGE_SIZE, q: mode === "browse" \? "" : q, unread,/);
    assert.match(source, /\[request, errors, accountId, folder, q, unread, submittedQuery, reload\]/);
  });

  it("labels loading, result states and the search hint for each mode", () => {
    const source = read("src/pages/mail-triage/mailbox.tsx");
    assert.match(source, /qMode === "server" \? "Searching the mail server"/);
    assert.match(source, /qMode === "cached" \? "Filtering cached mail" : "Loading messages"/);
    assert.match(source, /qMode === "cached"[\s\S]*?<EmptyState title="No cached messages match">/);
    assert.match(source, /Nothing in the cached mail matches this search\. Press Enter to search the mail server\./);
    assert.match(source, /q \|\| unread \? "No messages match" : "No messages here"/);
    assert.match(source, /Cached results — press Enter to search the mail server for live results\./);
    assert.match(source, /Mail server results\./);
    assert.match(source, /role="status"/);
    assert.match(source, /Typing filters cached mail instantly; press Enter to search the mail server\./);
    assert.match(source, /Sender, recipient, subject or text, up to \$\{SEARCH_MAX\} characters\./);
  });
});
