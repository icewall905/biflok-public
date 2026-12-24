// Mail › Mailbox › reader (04 §4.2 right pane, MC-18): one message's headers, its text as text, its
// attachments as downloads, Mark read/unread, the link to Postmaster's decision on the item, the
// Archive / Delete / Junk / Move actions (the Mailbox runs them), and Reply / Reply all / Forward /
// Generate reply (the Mailbox hands them to the MC-19 compose pane).
// Data: GET /mail/accounts/{id}/messages/{uid}?folder= (reads without marking it seen);
// POST /mail/accounts/{id}/messages/{uid}/seen {folder, seen} (the only write);
// GET /mail/accounts/{id}/messages/{uid}/attachments/{index}?folder= (a plain download link).
// Mail is untrusted (03 §3.6): every header, the text and every filename render as React text,
// NEVER as markup: no raw HTML injection.
import { useCallback, useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";

import type { Request } from "../../lib/api";
import { Link } from "../../lib/router";
import {
  attachmentHref, attachmentName, decisionLabel, humanSize, messagePath, messageSeenPath, seenActionLabel,
} from "../../lib/mail-triage-view";
import type { MailMessageDetail, MailSeen } from "../../lib/mail-triage-types";
import { Badge, Button, HexLoader, StatusMessage } from "../../ui";
import { problemText } from "./item";
import { DecisionPill } from "./charts";
import {
  IconArchive, IconBack, IconDownload, IconFile, IconForward, IconInbox, IconJunk, IconMailOpen, IconMove,
  IconReply, IconReplyAll, IconSparkle, IconTrash,
} from "./mail-icons";

/** The reader's job: open one message, toggle its Seen flag, hand the rest to compose (MC-19). */
export type MessageActions = {
  reply: (message: MailMessageDetail) => void;
  replyAll: (message: MailMessageDetail) => void;
  forward: (message: MailMessageDetail) => void;
  /** Generate reply: Postmaster drafts a reply in the compose pane; nothing is sent. */
  generate: (message: MailMessageDetail) => void;
  archive: () => void;
  remove: () => void;
  junk: () => void;
  inbox: () => void;
  /** Move to a named folder (server name). */
  move: (folder: string) => void;
  /** Narrow screens: back to the list. */
  back: () => void;
};

/** A folder the Move menu offers. */
export type MoveChoice = { name: string; label: string };

export type MessageReaderProps = {
  request: Request;
  errors: (error: unknown) => void;
  accountId: number;
  uid: number;
  folder: string;
  /** Told the Seen flag the server reports, so the list can move the row's marker. */
  onSeenChange?: (uid: number, folder: string, unread: boolean) => void;
  /** Compose and filing hooks: the Mailbox opens its compose pane or moves the message. */
  actions?: Partial<MessageActions>;
  /** Folders the Move menu offers (never the open one). */
  moveTargets?: MoveChoice[];
  /** The open folder's kind, so the toolbar offers "Not junk" / "Delete forever" where they fit. */
  folderKind?: string | null;
  /** A move or delete is under way for this message. */
  filing?: string | null;
  /** The message as the list already knows it, shown while the full text loads. */
  peek?: { from: string | null; subject: string; date: string } | null;
};

type Phase =
  | { kind: "loading" }
  | { kind: "error"; message: string }
  | { kind: "loaded"; message: MailMessageDetail };

/** The sender as a display name and a bare address, without inventing either. */
export function senderParts(from: string | null): { name: string; address: string } {
  const raw = (from ?? "").trim();
  if (!raw) return { name: "Unknown sender", address: "" };
  const match = raw.match(/^(.*?)\s*<([^>]+)>\s*$/);
  if (match) {
    const name = match[1].replace(/^["']|["']$/g, "").trim();
    const address = match[2].trim();
    return { name: name || address || "Unknown sender", address };
  }
  return { name: raw, address: "" };
}

/** Deterministic initials for the sender avatar: display-name words, else the first address letter. */
export function senderInitials(from: string | null): string {
  if (!from || !from.trim()) return "?";
  const { name, address } = senderParts(from);
  if (address && name === address) return name.slice(0, 1).toUpperCase() || "?";
  if (!address && name.includes("@") && !/\s/.test(name)) return name.slice(0, 1).toUpperCase() || "?";
  const words = name.split(/[\s._-]+/).filter(Boolean);
  const letters = (words.length > 1 ? words.slice(0, 2) : words).map(word => word[0] ?? "").join("");
  return letters.toUpperCase() || "?";
}

/** The row's date in full, in the reader: the local date and time, machine-readable in `dateTime`. */
function FullDate({ at }: { at: string | null }) {
  if (!at) return <>—</>;
  const ms = Date.parse(at);
  if (!Number.isFinite(ms)) return <>{at}</>;
  return <time dateTime={at}>{new Date(ms).toLocaleString()}</time>;
}

/** One header line; empty values show an em dash so the layout never collapses. */
function HeaderLine({ label, children }: { label: string; children: ReactNode }) {
  return <div>
    <dt>{label}</dt>
    <dd>{children || <>—</>}</dd>
  </div>;
}

/** The message reader for the selected row; the mailbox keys it by account, folder and uid. */
/** The Move menu: a native popover of the account's folders. */
function MoveMenu({ targets, busy, onMove }: { targets: MoveChoice[]; busy: boolean; onMove: (folder: string) => void }) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const close = (event: MouseEvent) => { if (!ref.current?.contains(event.target as Node)) setOpen(false); };
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, [open]);
  return <div className="mail-menu" ref={ref}>
    <Button className="mail-icon-btn" disabled={busy || targets.length === 0} aria-haspopup="menu" aria-expanded={open}
      title="Move to…" aria-label="Move to folder" onClick={() => setOpen(value => !value)}>
      <IconMove />
    </Button>
    {open && <ul className="mail-menu-list" role="menu" aria-label="Move to"
      onKeyDown={event => { if (event.key === "Escape") { event.stopPropagation(); setOpen(false); } }}>
      {targets.map(target => <li key={target.name} role="none">
        <button type="button" role="menuitem" autoFocus={target === targets[0]}
          onClick={() => { setOpen(false); onMove(target.name); }}>{target.label}</button>
      </li>)}
    </ul>}
  </div>;
}

export function MessageReader({
  request, errors, accountId, uid, folder, onSeenChange, actions, moveTargets = [], folderKind, filing, peek,
}: MessageReaderProps) {
  const [phase, setPhase] = useState<Phase>({ kind: "loading" });
  const [seenBusy, setSeenBusy] = useState(false);
  const [seenError, setSeenError] = useState<string | null>(null);
  // Stable, so a parent re-render does not refetch the message.
  const reportSeen = useCallback((value: boolean) => {
    onSeenChange?.(uid, folder, value);
  }, [onSeenChange, uid, folder]);

  // The message: a new account, folder or uid refetches; a stale answer for the old key is dropped.
  useEffect(() => {
    let active = true;
    setPhase({ kind: "loading" });
    setSeenError(null);
    void request<MailMessageDetail>(messagePath(accountId, uid, folder)).then(value => {
      if (!active) return;
      setPhase({ kind: "loaded", message: value });
      // Reading never marks read (PEEK), so the server's flag is the row's flag.
      reportSeen(value.unread);
    }).catch(error => {
      if (!active) return;
      setPhase({ kind: "error", message: problemText(error) });
      errors(error);
    });
    return () => { active = false; };
  }, [request, errors, accountId, uid, folder, reportSeen]);

  async function toggleSeen(message: MailMessageDetail) {
    setSeenBusy(true);
    setSeenError(null);
    try {
      const answer = await request<MailSeen>(messageSeenPath(accountId, uid),
        { folder, seen: message.unread }, "POST");
      const unread = typeof answer?.unread === "boolean" ? answer.unread : !message.unread;
      setPhase(current => current.kind === "loaded"
        ? { kind: "loaded", message: { ...current.message, unread } }
        : current);
      reportSeen(unread);
    } catch (error) {
      setSeenError(problemText(error));
    } finally {
      setSeenBusy(false);
    }
  }

  if (phase.kind === "loading") {
    return <article className="mail-reader mail-reader-loading" aria-busy="true">
      {peek
        ? <div className="mail-reader-scroll">
          <header className="mail-reader-head">
            <span className="mail-avatar" aria-hidden="true">{senderInitials(peek.from)}</span>
            <div className="mail-reader-who"><div className="mail-who-line"><strong>{senderParts(peek.from).name}</strong></div></div>
          </header>
          <h1 className="mail-reader-subject">{peek.subject || "(no subject)"}</h1>
          <div className="mail-skeleton" aria-label="Loading the message">
            <span /><span /><span /><span />
          </div>
        </div>
        : <div className="mail-state"><HexLoader label="Loading the message" /></div>}
    </article>;
  }
  if (phase.kind === "error") {
    // `original_gone` and the plain account 404 already read as words: the server's message shows.
    return <article className="mail-reader mail-reader-state">
      <div className="mail-state">
        <StatusMessage tone="error">Could not load the message: {phase.message}</StatusMessage>
      </div>
    </article>;
  }

  const message = phase.message;
  const triage = message.triage;
  const attachments = message.attachments ?? [];
  const sender = senderParts(message.from);

  const inTrash = folderKind === "trash";
  const inJunk = folderKind === "junk";
  const busyFiling = Boolean(filing);

  return <article className={`mail-reader${busyFiling ? " is-filing" : ""}`}>
    <header className="mail-reader-toolbar">
      <div className="mail-reader-actions" role="toolbar" aria-label="Message actions">
        {actions?.back && <Button className="mail-icon-btn mail-back-btn" onClick={() => actions.back?.()} aria-label="Back to the list" title="Back">
          <IconBack />
        </Button>}
        <span className="mail-tool-group">
          {folderKind !== "archive" && <Button className="mail-icon-btn" busy={filing === "archive"} disabled={busyFiling || !actions?.archive}
            onClick={() => actions?.archive?.()} aria-label="Archive" title="Archive (E)"><IconArchive /></Button>}
          <Button className="mail-icon-btn mail-danger-btn" busy={filing === "delete"} disabled={busyFiling || !actions?.remove}
            onClick={() => actions?.remove?.()} aria-label={inTrash ? "Delete forever" : "Delete"}
            title={inTrash ? "Delete forever" : "Delete (#)"}><IconTrash /></Button>
          {inJunk || inTrash
            ? <Button className="mail-icon-btn" busy={filing === "inbox"} disabled={busyFiling || !actions?.inbox}
              onClick={() => actions?.inbox?.()} aria-label={inJunk ? "Not junk" : "Move to Inbox"}
              title={inJunk ? "Not junk" : "Move to Inbox"}><IconInbox /></Button>
            : <Button className="mail-icon-btn" busy={filing === "junk"} disabled={busyFiling || !actions?.junk}
              onClick={() => actions?.junk?.()} aria-label="Junk" title="Mark as junk"><IconJunk /></Button>}
          {actions?.move && <MoveMenu targets={moveTargets} busy={busyFiling} onMove={name => actions.move?.(name)} />}
        </span>
        <span className="mail-tool-group">
          <Button className="mail-icon-btn" busy={seenBusy} onClick={() => void toggleSeen(message)}
            aria-label={seenActionLabel(message.unread)} title={`${seenActionLabel(message.unread)} (U)`}>
            <IconMailOpen />
          </Button>
        </span>
        <span className="mail-tool-group">
          <Button className="mail-icon-btn" disabled={!actions?.reply} onClick={() => actions?.reply?.(message)}
            aria-label="Reply" title="Reply (R)"><IconReply /></Button>
          <Button className="mail-icon-btn" disabled={!actions?.replyAll} onClick={() => actions?.replyAll?.(message)}
            aria-label="Reply all" title="Reply all (A)"><IconReplyAll /></Button>
          <Button className="mail-icon-btn" disabled={!actions?.forward} onClick={() => actions?.forward?.(message)}
            aria-label="Forward" title="Forward (F)"><IconForward /></Button>
        </span>
      </div>
      <Button variant="primary" className="mail-tool-btn mail-generate-btn"
        disabled={!actions?.generate} onClick={() => actions?.generate?.(message)} title="Postmaster drafts a reply for you to check (G)">
        <IconSparkle /><span>Generate reply</span>
      </Button>
    </header>

    {seenError && <div className="mail-reader-alert">
      <StatusMessage tone="warn">Could not change the read state: {seenError}</StatusMessage>
    </div>}

    <div className="mail-reader-scroll">
      <header className="mail-reader-head">
        <span className="mail-avatar" aria-hidden="true">{senderInitials(message.from)}</span>
        <div className="mail-reader-who">
          <div className="mail-who-line">
            <strong>{sender.name}</strong>
            {sender.address && <span className="mail-address">&lt;{sender.address}&gt;</span>}
          </div>
          <div className="mail-who-to">
            <span>To: {message.to || "—"}</span>
            {message.cc ? <span>Cc: {message.cc}</span> : null}
          </div>
        </div>
        <div className="mail-reader-when">
          <span className="mail-when-date"><FullDate at={message.date} /></span>
          {message.unread && <Badge tone="info">Unread</Badge>}
        </div>
      </header>

      <h1 className="mail-reader-subject">{message.subject || "(no subject)"}</h1>

      {triage && <Link className="mail-decision-link" to={`/mail/items/${triage.item_id}`}>
        <span>Postmaster</span>
        <DecisionPill decision={triage.decision}>{decisionLabel(triage.decision) || triage.decision}</DecisionPill>
        <span className="helper">Why?</span>
      </Link>}

      <details className="mail-details">
        <summary>Details</summary>
        <dl className="mail-headers mail-meta">
          <HeaderLine label="From">{message.from}</HeaderLine>
          <HeaderLine label="To">{message.to}</HeaderLine>
          {message.cc ? <HeaderLine label="Cc">{message.cc}</HeaderLine> : null}
          {message.reply_to ? <HeaderLine label="Reply-To">{message.reply_to}</HeaderLine> : null}
          <HeaderLine label="Date"><FullDate at={message.date} /></HeaderLine>
          {message.message_id ? <HeaderLine label="Message-ID">{message.message_id}</HeaderLine> : null}
        </dl>
      </details>

      {message.text_truncated && <StatusMessage tone="info">
        This message is too long to show in full; the text below is shortened.
      </StatusMessage>}

      <pre className="mail-text mail-body" style={{ whiteSpace: "pre-wrap", wordBreak: "break-word", margin: 0 }}>{message.text}</pre>

      {attachments.length > 0 && <section className="mail-attachments-section">
        <h3>Attachments</h3>
        <ul className="mail-attachments" aria-label="Attachments">
          {attachments.map(attachment => <li key={attachment.index} className="mail-attachment">
            <span className="mail-attachment-icon" aria-hidden="true"><IconFile /></span>
            <span className="mail-attachment-info">
              <a href={attachmentHref(accountId, uid, attachment.index, folder)} download={attachmentName(attachment)}>
                <span className="mail-attachment-name">{attachmentName(attachment)}</span>
                <span className="mail-attachment-dl"><IconDownload /><span>Download</span></span>
              </a>
              <span className="helper mail-attachment-meta">
                {humanSize(attachment.size)}{attachment.content_type ? ` · ${attachment.content_type}` : ""}
              </span>
            </span>
          </li>)}
        </ul>
      </section>}
    </div>
  </article>;
}
