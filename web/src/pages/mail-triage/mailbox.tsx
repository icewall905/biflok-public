// Mail › Mailbox (04 §4.2, left and middle panes plus the MC-18 reader on the right): the account
// picker, the folder list and the message list with search, "Unread only" and Load more. "New mail"
// and the reader's Reply / Reply all / Forward / Generate reply open the MC-19 compose pane in
// place of the reader (04 §4.3). Archive / Delete / Junk / Move take the row out of the list at
// once and put it back if the mail server refuses; Delete from Trash asks first. Keyboard:
// j/k next/previous, e archive, # or Delete delete, u read/unread, r/a/f reply/all/forward,
// g generate reply, c new mail, / search, Esc close.
// Data: GET /mail/accounts; GET /mail/accounts/{id}/folders;
// GET /mail/accounts/{id}/messages?folder=&offset=&limit=&q=&unread= (live IMAP: browse and Enter search);
// GET /mail/accounts/{id}/messages/cached?... (instant cached search; limit ≤ 50, q ≤ 200 ASCII);
// POST /mail/accounts/{id}/messages/{uid}/move {folder, to | to_folder};
// POST /mail/accounts/{id}/messages/{uid}/delete {folder, permanent}.
// Mail is untrusted (06 §6.1): every header renders as text, never as markup.
import { useCallback, useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";

import { createPortal } from "react-dom";

import { type PageProps } from "../../lib/api";
import { relativeTime } from "../../lib/hive-view";
import {
  decisionLabel, deletePath, errorCode, folderLabel, messageFrom, messageSeenPath, messagesPath, movedLine,
  movePath, SEARCH_MAX, searchMode, sendErrorMessage, sortFolders, type MoveKind,
  type MailTarget, mailTarget,
} from "../../lib/mail-triage-view";
import { hashParam, navigate } from "../../lib/router";
import type { MailAccount, MailFolder, MailMessage, MailMessagePage, MailSeen } from "../../lib/mail-triage-types";
import {
  Button, EmptyState, HexLoader, Page, SelectField, StatusMessage, Tabs, Toggle,
  type Option, type TabItem,
} from "../../ui";
import { problemText } from "./item";
import { DecisionPill } from "./charts";
import { ComposeForm, type ComposeTarget } from "./compose";
import {
  FolderIcon, IconArchive, IconCompose, IconInstall, IconMail, IconMailOpen, IconPaperclip, IconPopOut, IconRefresh,
  IconSearch, IconTrash,
} from "./mail-icons";
import {
  consoleUrl, installMailApp, isMailWindow, onInstallPrompt, popOutMail, runningInstalled, type InstallPrompt,
} from "../../lib/mail-window";
import { MessageReader, type MoveChoice } from "./message";

/** The compose pane the Mailbox shows in place of the reader: a message's reply/forward (with or
 *  without Postmaster's draft), or a new mail. Cleared when the selection, account or folder changes. */
type ComposeState =
  | { mode: "reply" | "reply_all" | "forward"; uid: number; folder: string; generate?: boolean }
  | { mode: "new" };

/** What a filing action does: a folder kind, a named folder, or delete (to Trash or for good). */
type Filing =
  | { kind: MoveKind }
  | { kind: "folder"; folder: string }
  | { kind: "delete"; permanent: boolean };

type Toast = { id: number; tone: "ok" | "error"; text: string };

/** Where the shortcut came from: never while typing in a field. */
function typing(target: EventTarget | null): boolean {
  const element = target as HTMLElement | null;
  if (!element) return false;
  const tag = element.tagName;
  return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || element.isContentEditable;
}

/** The server's page cap (04 §4.2: limit max 50). */
export const PAGE_SIZE = 50;
const SEARCH_DELAY_MS = 120;

/** The page frame (heading + tabs), the same tabs the other Mail pages show, Mailbox active. */
export function MailboxFrame({ children }: { children: ReactNode }) {
  const tabs: TabItem[] = [
    { id: "mailbox", label: "Mailbox", to: "/mail" },
    { id: "postmaster", label: "Postmaster", to: "/mail/postmaster" },
    { id: "activity", label: "Activity", to: "/mail/activity" },
    { id: "sent", label: "Sent", to: "/mail/sent" },
    { id: "settings", label: "Settings", to: "/mail/settings" },
  ];
  return <Page title="Mail" blurb="Your mail: folders and messages. Postmaster's decisions show beside them."
    actions={<MailWindowActions />}>
    <Tabs tabs={tabs} active="mailbox" label="Mail sections" />
    {children}
  </Page>;
}

/** Pop out (in the console) or Install / Open console (in the Mail window). */
export function MailWindowActions() {
  const mailWindow = isMailWindow();
  const [prompt, setPrompt] = useState<InstallPrompt | null>(null);
  useEffect(() => (mailWindow ? onInstallPrompt(setPrompt) : undefined), [mailWindow]);
  if (!mailWindow) {
    return <Button className="mail-popout" onClick={() => popOutMail("/mail")}
      title="Open Mail in its own window, which you can install as an app">
      <IconPopOut /> Pop out
    </Button>;
  }
  return <>
    {prompt && !runningInstalled() && <Button className="mail-install" onClick={() => void installMailApp()}
      title="Install Biflok Mail as its own app">
      <IconInstall /> Install app
    </Button>}
    <a className="secondary mail-open-console" href={consoleUrl("/home")} target="_blank" rel="noopener">
      Open console
    </a>
  </>;
}

/** A message's date as the list shows it: the local date and time, in full on hover. */
function MessageDate({ at }: { at: string }) {
  const ms = Date.parse(at);
  if (!Number.isFinite(ms)) return <span className="helper">—</span>;
  return <time dateTime={at} title={new Date(ms).toLocaleString()}>
    {relativeTime(at, Date.now()) || new Date(ms).toLocaleDateString()}
  </time>;
}

type ListPhase =
  | { kind: "loading" }
  | { kind: "error"; message: string }
  | { kind: "loaded"; messages: MailMessage[]; next: number | null };

/** The stand-in row for a linked message until the list has the real one. */
const linkedMessage = ({ uid, folder }: MailTarget): MailMessage => ({
  uid, folder, date: "", from_name: null, from_addr: null, to: "", subject: "",
  unread: false, has_attachments: false, triage: null,
});

/** The Mailbox tab: account, folder list, message list, search, unread filter and paging. */
export function MailboxPage({ request, errors }: PageProps) {
  const [accounts, setAccounts] = useState<MailAccount[] | null>(null);
  const [accountError, setAccountError] = useState<string | null>(null);
  const [accountId, setAccountId] = useState<number | null>(null);
  const [folders, setFolders] = useState<MailFolder[] | null>(null);
  const [foldersError, setFoldersError] = useState<string | null>(null);
  const [folder, setFolder] = useState<string>("INBOX");
  const [search, setSearch] = useState("");
  const [q, setQ] = useState("");
  // The text searched on the mail server when Enter was pressed; editing clears it.
  const [submittedQuery, setSubmittedQuery] = useState<string | null>(null);
  const [unread, setUnread] = useState(false);
  const [phase, setPhase] = useState<ListPhase>({ kind: "loading" });
  const [more, setMore] = useState(false);
  const [moreError, setMoreError] = useState<string | null>(null);
  const [selected, setSelected] = useState<MailMessage | null>(null);
  const [selectedFolder, setSelectedFolder] = useState("");
  const [compose, setCompose] = useState<ComposeState | null>(null);
  // The list a later page appends to, and the account+filter it was loaded for.
  const loadedFor = useRef<string>("");
  const [reload, setReload] = useState(0);
  const [filing, setFiling] = useState<{ uid: number; folder: string; action: string } | null>(null);
  const [confirmForever, setConfirmForever] = useState<MailMessage | null>(null);
  // Bumped when the list changes the open message's read flag, so the reader shows it too.
  const [readerNonce, setReaderNonce] = useState(0);
  const [toasts, setToasts] = useState<Toast[]>([]);
  const toastId = useRef(0);
  const searchRef = useRef<HTMLInputElement>(null);
  // A link such as Overview's names one message; it is opened once, when its folders are known.
  const [linked] = useState(() => mailTarget(hashParam));
  const pending = useRef(linked);

  const say = useCallback((tone: Toast["tone"], text: string) => {
    const id = ++toastId.current;
    setToasts(current => [...current.slice(-2), { id, tone, text }]);
    setTimeout(() => setToasts(current => current.filter(toast => toast.id !== id)), tone === "error" ? 6000 : 3200);
  }, []);

  // The accounts: the picker shows when there is more than one, the first is chosen otherwise.
  useEffect(() => {
    let active = true;
    setAccounts(null);
    setAccountError(null);
    void request<MailAccount[]>("/mail/accounts").then(value => {
      if (!active) return;
      const list = Array.isArray(value) ? value : [];
      setAccounts(list);
      setAccountId(current => (current != null && list.some(account => account.id === current))
        ? current : (list.find(account => account.id === linked?.accountId) ?? list[0])?.id ?? null);
    }).catch(error => {
      if (!active) return;
      setAccountError(problemText(error));
      errors(error);
    });
    return () => { active = false; };
  }, [request, errors, linked]);

  // The folders of the chosen account; the open folder resets to the first one (INBOX first).
  useEffect(() => {
    if (accountId == null) { setFolders(null); return; }
    let active = true;
    setFolders(null);
    setFoldersError(null);
    void request<MailFolder[]>(`/mail/accounts/${accountId}/folders`).then(value => {
      if (!active) return;
      const list = sortFolders(Array.isArray(value) ? value : []);
      setFolders(list);
      setFolder(current => list.some(entry => entry.name === current)
        ? current : list[0]?.name ?? "");
      setSelected(null);
      setSelectedFolder("");
      setCompose(null);
      setSubmittedQuery(null);
      const target = pending.current;
      pending.current = null;
      if (target && target.accountId === accountId && list.some(entry => entry.name === target.folder)) {
        setFolder(target.folder);
        setSelected(linkedMessage(target));
        setSelectedFolder(target.folder);
      }
      // The link has done its job: a reload should not reopen a message already moved on from.
      if (target) navigate("/mail", { replace: true });
    }).catch(error => {
      if (!active) return;
      setFolders([]);
      setFoldersError(problemText(error));
      errors(error);
    });
    return () => { active = false; };
  }, [request, errors, accountId]);

  const qMode = searchMode(q, submittedQuery);

  // The search box waits for a pause before it filters cached mail (q ≤ 200 ASCII, else 422).
  useEffect(() => {
    if (search === q) return;
    const timer = setTimeout(() => setQ(search.slice(0, SEARCH_MAX)), SEARCH_DELAY_MS);
    return () => clearTimeout(timer);
  }, [search, q]);

  function submitSearch() {
    const value = search.slice(0, SEARCH_MAX);
    setQ(value);
    setSubmittedQuery(value.trim() ? value : null);
  }

  // The first page of the list: a new account, folder, filter or mode replaces everything.
  useEffect(() => {
    if (accountId == null || !folder) return;
    let active = true;
    const mode = searchMode(q, submittedQuery);
    const key = `${accountId}|${folder}|${q}|${unread}|${mode}`;
    loadedFor.current = key;
    setPhase({ kind: "loading" });
    setMore(false);
    setMoreError(null);
    void request<MailMessagePage>(messagesPath(mode, accountId, {
      folder, offset: 0, limit: PAGE_SIZE, q: mode === "browse" ? "" : q, unread,
    })).then(value => {
      if (!active) return;
      setPhase({ kind: "loaded", messages: value.messages, next: value.next_offset });
    }).catch(error => {
      if (!active) return;
      setPhase({ kind: "error", message: problemText(error) });
      errors(error);
    });
    return () => { active = false; };
  }, [request, errors, accountId, folder, q, unread, submittedQuery, reload]);

  async function loadMore() {
    if (phase.kind !== "loaded" || phase.next == null || accountId == null) return;
    const mode = searchMode(q, submittedQuery);
    const key = `${accountId}|${folder}|${q}|${unread}|${mode}`;
    setMore(true);
    setMoreError(null);
    try {
      const value = await request<MailMessagePage>(messagesPath(mode, accountId, {
        folder, offset: phase.next, limit: PAGE_SIZE, q: mode === "browse" ? "" : q, unread,
      }));
      // A filter change while the page was loading wins: that page belongs to another list.
      if (loadedFor.current !== key) return;
      setPhase(current => current.kind === "loaded"
        ? { kind: "loaded", messages: [...current.messages, ...value.messages], next: value.next_offset }
        : current);
    } catch (error) {
      setMoreError(problemText(error));
    } finally {
      setMore(false);
    }
  }

  // The reader's Seen answer moves the selected row's marker and, if that list is shown, its row.
  const seenChanged = useCallback((messageUid: number, messageFolder: string, unread: boolean) => {
    setSelected(current => (current && current.uid === messageUid && current.folder === messageFolder)
      ? { ...current, unread } : current);
    setPhase(current => current.kind === "loaded"
      ? { kind: "loaded", next: current.next, messages: current.messages.map(row =>
        row.uid === messageUid && row.folder === messageFolder ? { ...row, unread } : row) }
      : current);
  }, []);

  const same = (a: { uid: number; folder: string }, b: { uid: number; folder: string }) =>
    a.uid === b.uid && a.folder === b.folder;
  const messages = phase.kind === "loaded" ? phase.messages : [];
  const currentFolder = folders?.find(entry => entry.name === folder) ?? null;
  const narrow = () => typeof window !== "undefined" && window.matchMedia?.("(max-width: 700px)").matches;

  /** Archive, junk, move or delete one message: out of the list at once, back in if refused. */
  async function file(row: MailMessage, action: Filing) {
    if (accountId == null || filing) return;
    if (action.kind === "delete" && !action.permanent && currentFolder?.special === "trash") {
      setConfirmForever(row);
      return;
    }
    const index = messages.findIndex(entry => same(entry, row));
    const next = messages[index + 1] ?? messages[index - 1] ?? null;
    const wasSelected = selected != null && same(selected, row);
    setFiling({ uid: row.uid, folder: row.folder, action: action.kind === "folder" ? "move" : action.kind });
    setPhase(current => current.kind === "loaded"
      ? { ...current, messages: current.messages.filter(entry => !same(entry, row)) } : current);
    if (wasSelected) {
      const follow = narrow() ? null : next;
      setSelected(follow);
      setSelectedFolder(follow?.folder ?? "");
      setCompose(null);
    }
    const restore = () => {
      setPhase(current => {
        if (current.kind !== "loaded" || current.messages.some(entry => same(entry, row))) return current;
        const list = [...current.messages];
        list.splice(Math.min(Math.max(index, 0), list.length), 0, row);
        return { ...current, messages: list };
      });
      if (wasSelected) { setSelected(row); setSelectedFolder(row.folder); }
    };
    try {
      const path = action.kind === "delete" ? deletePath(accountId, row.uid) : movePath(accountId, row.uid);
      const body = action.kind === "delete" ? { folder: row.folder, permanent: action.permanent }
        : action.kind === "folder" ? { folder: row.folder, to_folder: action.folder }
          : { folder: row.folder, to: action.kind };
      const result = await request<{ moved_to: string | null; deleted?: boolean }>(path, body, "POST");
      say("ok", movedLine(result, action.kind === "folder" ? undefined : action.kind));
    } catch (error) {
      restore();
      if (errorCode(error) === "confirm_permanent") setConfirmForever(row);
      else say("error", sendErrorMessage(error));
    } finally {
      setFiling(null);
    }
  }

  /** The row's read/unread button: flips the marker at once, back if the server refuses. */
  async function toggleRead(row: MailMessage) {
    if (accountId == null) return;
    const unreadNow = !row.unread;
    seenChanged(row.uid, row.folder, unreadNow);
    try {
      const answer = await request<MailSeen>(messageSeenPath(accountId, row.uid), { folder: row.folder, seen: row.unread }, "POST");
      const value = typeof answer?.unread === "boolean" ? answer.unread : unreadNow;
      seenChanged(row.uid, row.folder, value);
      if (selected && same(selected, row)) setReaderNonce(value => value + 1);
    } catch (error) {
      seenChanged(row.uid, row.folder, row.unread);
      say("error", `Could not change the read state: ${problemText(error)}`);
    }
  }

  function select(row: MailMessage | null) {
    setSelected(row);
    setSelectedFolder(row?.folder ?? "");
    setCompose(null);
  }

  // A message opened from a link starts as a bare uid; its list row fills in who and what.
  useEffect(() => {
    if (!selected || selected.date || phase.kind !== "loaded") return;
    const row = phase.messages.find(entry => same(entry, selected));
    if (row) setSelected(row);
  }, [selected, phase]);

  // Keep the selected row in view when the keyboard moves it.
  useEffect(() => {
    document.querySelector(".mail-message.is-selected")?.scrollIntoView?.({ block: "nearest" });
  }, [selected]);

  // Keyboard shortcuts; the handler is re-bound each render so it sees the current list.
  const keys = useRef<(event: KeyboardEvent) => void>(() => {});
  keys.current = (event: KeyboardEvent) => {
    if (event.defaultPrevented || event.metaKey || event.ctrlKey || event.altKey) return;
    if (confirmForever) return;
    if (typing(event.target)) {
      if (event.key === "Escape" && event.target === searchRef.current) searchRef.current?.blur();
      return;
    }
    if (compose) return;
    const index = selected ? messages.findIndex(entry => same(entry, selected)) : -1;
    const act = (handled: () => void) => { event.preventDefault(); handled(); };
    switch (event.key) {
      case "j": case "ArrowDown": {
        const next = messages[index + 1];
        if (next) act(() => select(next));
        break;
      }
      case "k": case "ArrowUp": {
        const previous = index > 0 ? messages[index - 1] : null;
        if (previous) act(() => select(previous));
        break;
      }
      case "/": act(() => searchRef.current?.focus()); break;
      case "c": act(() => setCompose({ mode: "new" })); break;
      case "Escape": if (selected) act(() => select(null)); break;
      default:
        if (!selected) return;
        switch (event.key) {
          case "e": act(() => void file(selected, { kind: currentFolder?.special === "archive" ? "inbox" : "archive" })); break;
          case "#": case "Delete": act(() => void file(selected, { kind: "delete", permanent: false })); break;
          case "!": act(() => void file(selected, { kind: "junk" })); break;
          case "u": act(() => void toggleRead(selected)); break;
          case "r": act(() => setCompose({ mode: "reply", uid: selected.uid, folder: selectedFolder })); break;
          case "a": act(() => setCompose({ mode: "reply_all", uid: selected.uid, folder: selectedFolder })); break;
          case "f": act(() => setCompose({ mode: "forward", uid: selected.uid, folder: selectedFolder })); break;
          case "g": act(() => setCompose({ mode: "reply", uid: selected.uid, folder: selectedFolder, generate: true })); break;
        }
    }
  };
  useEffect(() => {
    const listener = (event: KeyboardEvent) => keys.current(event);
    window.addEventListener("keydown", listener);
    return () => window.removeEventListener("keydown", listener);
  }, []);

  const account = accounts?.find(entry => entry.id === accountId) ?? null;
  const accountOptions: Option[] = (accounts ?? []).map(entry => ({
    value: String(entry.id),
    label: `${entry.label || entry.address}${entry.label && entry.address ? ` (${entry.address})` : ""}`,
  }));

  const accountPicker = accounts && accounts.length > 1
    ? <SelectField label="Account" value={accountId == null ? "" : String(accountId)} options={accountOptions}
      onChange={value => { setAccountId(Number(value)); setCompose(null); setSubmittedQuery(null); }} />
    : null;

  const folderList = folders == null
    ? <div className="mail-side-state"><HexLoader label="Loading folders" /></div>
    : foldersError
      ? <div className="mail-side-state"><StatusMessage tone="error">Could not load the folders: {foldersError}</StatusMessage></div>
      : folders.length === 0
        ? <div className="mail-side-state"><EmptyState title="No folders">This account has no folders.</EmptyState></div>
        : <ul className="mail-folders" aria-label="Folders">
          {folders.map(entry => {
            const current = entry.name === folder;
            return <li key={entry.name} className="mail-folder">
              <button type="button" className={current ? "mail-folder-btn is-active" : "mail-folder-btn"}
                aria-current={current ? "true" : undefined}
                onClick={() => { setFolder(entry.name); select(null); setSubmittedQuery(null); }}>
                <FolderIcon special={entry.special} />
                <span className="mail-folder-name">{folderLabel(entry)}</span>
              </button>
            </li>;
          })}
        </ul>;

  const listBody = phase.kind === "loading"
    ? <div className="mail-list-skeleton" role="status" aria-label={qMode === "server" ? "Searching the mail server"
      : qMode === "cached" ? "Filtering cached mail" : "Loading messages"}>
      {Array.from({ length: 7 }, (_, index) => <div key={index} className="mail-skeleton-row" aria-hidden="true">
        <span /><span /><span />
      </div>)}
    </div>
    : phase.kind === "error"
      ? <div className="mail-state"><StatusMessage tone="error">Could not load the messages: {phase.message}</StatusMessage></div>
      : phase.messages.length === 0
        ? <div className="mail-state">
          {qMode === "cached"
            ? <EmptyState title="No cached messages match">
              Nothing in the cached mail matches this search. Press Enter to search the mail server.
            </EmptyState>
            : <EmptyState title={q || unread ? "No messages match" : "No messages here"}>
              {q || unread ? "Clear the search or the unread filter to see more." : "This folder is empty."}
            </EmptyState>}
        </div>
        : <>
          <ul className="mail-messages" aria-label="Messages">
            {phase.messages.map(row => {
              const active = selected?.uid === row.uid && selectedFolder === row.folder;
              const busy = filing != null && same(filing, row);
              return <li key={`${row.folder}:${row.uid}`}
                className={`mail-message${row.unread ? " is-unread" : ""}${active ? " is-selected" : ""}${busy ? " is-busy" : ""}`}>
                <button type="button" className="mail-message-row"
                  aria-current={active ? "true" : undefined}
                  onClick={() => select(row)}>
                  <span className="mail-unread" title={row.unread ? "Unread" : "Read"} aria-label={row.unread ? "Unread" : "Read"} />
                  <span className="mail-row-main">
                    <span className="mail-row-top">
                      <strong className="mail-sender">{messageFrom(row)}</strong>
                      <span className="mail-row-date helper"><MessageDate at={row.date} /></span>
                    </span>
                    <span className="mail-row-bottom">
                      <span className="mail-subject">{row.subject || <span className="helper">(no subject)</span>}</span>
                      {row.has_attachments && <span className="mail-clip" role="img" title="Has attachments" aria-label="Has attachments">
                        <IconPaperclip />
                      </span>}
                    </span>
                    {row.triage && <span className="mail-row-triage"><DecisionPill decision={row.triage.decision}>
                      {decisionLabel(row.triage.decision) || row.triage.decision}
                    </DecisionPill></span>}
                  </span>
                </button>
                <span className="mail-row-actions" role="group" aria-label="Quick actions">
                  {currentFolder?.special !== "archive" && <button type="button" className="mail-row-action" title="Archive"
                    aria-label={`Archive ${row.subject || "message"}`} disabled={filing != null}
                    onClick={() => void file(row, { kind: "archive" })}><IconArchive /></button>}
                  <button type="button" className="mail-row-action" title={row.unread ? "Mark read" : "Mark unread"}
                    aria-label={`${row.unread ? "Mark read" : "Mark unread"}: ${row.subject || "message"}`}
                    onClick={() => void toggleRead(row)}><IconMailOpen /></button>
                  <button type="button" className="mail-row-action is-danger" title="Delete"
                    aria-label={`Delete ${row.subject || "message"}`} disabled={filing != null}
                    onClick={() => void file(row, { kind: "delete", permanent: false })}><IconTrash /></button>
                </span>
              </li>;
            })}
          </ul>
          {moreError && <div className="mail-list-foot"><StatusMessage tone="warn">Could not load more messages: {moreError}</StatusMessage></div>}
          {phase.next != null && <div className="button-line">
            <Button busy={more} onClick={() => void loadMore()}>Load more</Button>
          </div>}
        </>;

  // The reader is keyed by account, folder and uid so a new selection refetches and a stale answer
  // for the old message is dropped; its Seen answer updates the selected row and the list marker.
  // The reader's action buttons hand the selected message to the compose pane.
  const closeCompose = () => setCompose(null);
  const compoTarget: ComposeTarget | null = compose && accountId != null
    ? compose.mode === "new"
      ? { kind: "new", accountId, folder: null, uid: null }
      : { kind: compose.mode, accountId, folder: compose.folder, uid: compose.uid, generate: compose.generate }
    : null;
  const moveTargets: MoveChoice[] = (folders ?? [])
    .filter(entry => entry.name !== folder && entry.special !== "drafts" && entry.special !== "sent")
    .map(entry => ({ name: entry.name, label: folderLabel(entry) }));
  let reader;
  if (compoTarget) {
    reader = <ComposeForm key={`${compoTarget.kind}|${compoTarget.accountId}|${compoTarget.folder ?? ""}|${compoTarget.uid ?? ""}|${compoTarget.generate ? "g" : ""}`}
      request={request} target={compoTarget} onClose={closeCompose}
      onSent={() => say("ok", "Sent")} />;
  } else if (selected && accountId != null) {
    const row = selected;
    reader = <MessageReader key={`${accountId}|${selectedFolder}|${selected.uid}|${readerNonce}`} request={request}
      errors={errors} accountId={accountId} uid={selected.uid} folder={selectedFolder}
      onSeenChange={seenChanged}
      moveTargets={moveTargets}
      folderKind={currentFolder?.special ?? null}
      filing={filing && same(filing, row) ? filing.action : null}
      peek={row.date ? { from: messageFrom(row), subject: row.subject, date: row.date } : null}
      actions={{
        reply: () => setCompose({ mode: "reply", uid: row.uid, folder: selectedFolder }),
        replyAll: () => setCompose({ mode: "reply_all", uid: row.uid, folder: selectedFolder }),
        forward: () => setCompose({ mode: "forward", uid: row.uid, folder: selectedFolder }),
        generate: () => setCompose({ mode: "reply", uid: row.uid, folder: selectedFolder, generate: true }),
        archive: () => void file(row, { kind: "archive" }),
        remove: () => void file(row, { kind: "delete", permanent: false }),
        junk: () => void file(row, { kind: "junk" }),
        inbox: () => void file(row, { kind: "inbox" }),
        move: name => void file(row, { kind: "folder", folder: name }),
        back: () => select(null),
      }} />;
  } else {
    reader = <div className="mail-reader-empty">
      <span className="mail-reader-empty-icon" aria-hidden="true"><IconMail /></span>
      <EmptyState title="No message selected">Pick a message to read it.</EmptyState>
    </div>;
  }

  if (accounts == null) {
    return <MailboxFrame>
      {accountError
        ? <StatusMessage tone="error">Could not load the accounts: {accountError}</StatusMessage>
        : <div className="mail-app-state"><HexLoader label="Loading accounts" /></div>}
    </MailboxFrame>;
  }

  if (accounts.length === 0) {
    return <MailboxFrame>
      <div className="mail-app-state"><EmptyState title="No mailbox">No mail account is set up for you. Add one in Settings → Accounts.</EmptyState></div>
    </MailboxFrame>;
  }

  const folderTitle = currentFolder ? folderLabel(currentFolder) : (folder || "Mail");
  const accountName = account ? account.label || account.address : "";
  const accountAddress = account?.label ? account.address : "";
  const accountInitial = (accountName || accountAddress || "M").trim().slice(0, 1).toUpperCase() || "M";

  const reading = Boolean(compose || selected);
  return <MailboxFrame>
    <div className={`mail-app${reading ? " is-reading" : ""}`}>
      <aside className="mail-sidebar" aria-label="Mailboxes">
        <div className="mail-account-head">
          <span className="mail-account-avatar" aria-hidden="true">{accountInitial}</span>
          <div className="mail-account-text">
            <strong>{accountName || "Mail"}</strong>
            {accountAddress ? <small>{accountAddress}</small> : null}
          </div>
        </div>
        {accountPicker && <div className="mail-account-picker">{accountPicker}</div>}
        <p className="mail-side-label">Mailboxes</p>
        {folderList}
      </aside>

      <section className="mail-list-pane" aria-label="Message list">
        <header className="mail-toolbar">
          <div className="mail-toolbar-title">
            <h2>{folderTitle}</h2>
            {accountName && <span className="mail-toolbar-sub">{accountName}</span>}
          </div>
          <span className="mail-toolbar-actions">
            <Button className="mail-icon-btn" onClick={() => setReload(value => value + 1)}
              aria-label="Refresh" title="Refresh"><IconRefresh /></Button>
            <Button variant="primary" className="mail-compose-btn" onClick={() => setCompose({ mode: "new" })} title="New mail (C)">
              <IconCompose /><span>New mail</span>
            </Button>
          </span>
        </header>
        <div className="mail-list-controls">
          <div className="mail-search">
            <span className="mail-search-icon" aria-hidden="true"><IconSearch /></span>
            <form onSubmit={event => { event.preventDefault(); submitSearch(); }}>
              <input ref={searchRef} type="search" value={search} maxLength={SEARCH_MAX} placeholder="Search mail  /"
                aria-label="Search" aria-describedby="mail-search-hint"
                onChange={event => {
                  const value = event.target.value;
                  setSearch(value);
                  setSubmittedQuery(null);
                  if (value === "") setQ("");
                }} />
            </form>
          </div>
          <p id="mail-search-hint" className="visually-hidden">
            {`Sender, recipient, subject or text, up to ${SEARCH_MAX} characters. Typing filters cached mail instantly; press Enter to search the mail server.`}
          </p>
          <div className="mail-list-filters">
            <div className="mail-unread-toggle"><Toggle label="Unread only" checked={unread} onChange={setUnread} /></div>
            {q && qMode === "cached" && <p className="helper mail-list-status" role="status">
              Cached results — press Enter to search the mail server for live results.
            </p>}
            {q && qMode === "server" && phase.kind !== "loading" && <p className="helper mail-list-status" role="status">
              Mail server results.
            </p>}
          </div>
        </div>
        <div className="mail-list-body" aria-live="polite">{listBody}</div>
      </section>

      <section className="mail-reader-pane" aria-label="Reading pane">{reader}</section>
    </div>
    <div className="mail-toasts" role="status" aria-live="polite">
      {toasts.map(toast => <div key={toast.id} className={`mail-toast is-${toast.tone}`}>{toast.text}</div>)}
    </div>
    {confirmForever && <DeleteForeverDialog
      subject={confirmForever.subject}
      onCancel={() => setConfirmForever(null)}
      onConfirm={() => { const row = confirmForever; setConfirmForever(null); void file(row, { kind: "delete", permanent: true }); }} />}
  </MailboxFrame>;
}

/** Deleting for good cannot be undone, so it is asked first. */
function DeleteForeverDialog({ subject, onCancel, onConfirm }: { subject: string; onCancel: () => void; onConfirm: () => void }) {
  const ref = useRef<HTMLButtonElement>(null);
  useEffect(() => { ref.current?.focus(); }, []);
  return createPortal(<div className="mail-confirm-backdrop" onMouseDown={event => { if (event.target === event.currentTarget) onCancel(); }}>
    <div className="mail-confirm" role="alertdialog" aria-modal="true" aria-labelledby="mail-forever-title"
      onKeyDown={event => { if (event.key === "Escape") { event.stopPropagation(); onCancel(); } }}>
      <h2 id="mail-forever-title">Delete for good?</h2>
      <p>“{subject || "(no subject)"}” is removed from the mail server. This cannot be undone.</p>
      <div className="button-line mail-confirm-actions">
        <Button onClick={onCancel}>Cancel</Button>
        <button type="button" className="secondary danger" ref={ref} onClick={onConfirm}>Delete forever</button>
      </div>
    </div>
  </div>, document.body);
}
