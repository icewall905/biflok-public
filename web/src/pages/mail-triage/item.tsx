// Mail triage › one message (07 §7.3, detail page /mail-triage/items/:id): the headers, why
// Postmaster decided what it did, the alert it sent, the excerpt, the images considered, the
// decision history (with a re-run's diff) and the event trail, plus the actions Correct, Re-run →
// Apply / Discard, Retry now, Mark unread and Copy message-id.
// Data: GET /mail-triage/items/{id}; POST …/correct, …/rerun, …/decisions/{decision_id}/apply,
// …/retry, …/mark-unread (05 §5.1). Mail is untrusted data (06 §6.1): everything shown here is
// rendered as text, never as markup.
import { useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";

import type { PageProps } from "../../lib/api";
import { relativeTime } from "../../lib/hive-view";
import {
  confidencePct, decisionLabel, diffDecisions, type DecisionDiffField, type DecisionLike,
} from "../../lib/mail-triage-view";
import type {
  Classification, ItemDetail, ItemEvent, ItemImage, ItemSummary, Profile,
} from "../../lib/mail-triage-types";
import { Link, navigate } from "../../lib/router";
import {
  Badge, Button, Card, Checkbox, EmptyState, Field, HexLoader, Page, Section, StatusMessage, TextField,
} from "../../ui";
import { MailTriageFrame, actionText, decidedByText, decisionBadgeText } from "./activity";
import { ConfidenceMeter, DecisionPill } from "./charts";

/** A decision may be corrected while it is shown, so 403 reads as the contract's message (07 §7.6). */
const FORBIDDEN = "You can only see your own mailboxes";

/** A failed request's text: the contract's wording for 403, the server's own otherwise. */
export function problemText(error: unknown): string {
  const status = (error as { status?: number }).status;
  if (status === 403) return FORBIDDEN;
  return (error as Error).message;
}

/** Retry is offered only while the worker may pick the item up (server: service.retry). */
export function canRetry(row: Pick<ItemDetail, "state" | "decision">): boolean {
  return row.decision === "deferred" || row.state === "retry_wait";
}

/** Mark unread is offered only for a message Postmaster marked read (06 §6.2, 05 §5.1). */
export function canMarkUnread(row: Pick<ItemDetail, "action" | "important">): boolean {
  // The service's own guard: dismissed (not important) and marked read, with no alert sent.
  return row.action === "marked_read" && row.important !== true;
}

/** The decision a re-run is compared with: the last applied one, else the first ever. */
export function appliedDecision(decisions: readonly Classification[]): Classification | null {
  const applied = decisions.filter(decision => decision.applied);
  return applied[applied.length - 1] ?? decisions[0] ?? null;
}

/** Why-this-decision lines in the order 07 §7.3 lists them. */
export function whyFacts(row: Pick<ItemDetail, "reason" | "skip_reason" | "confidence" | "category"
  | "suspicious" | "upgraded" | "decided_by" | "model_name">): Array<[string, string]> {
  const facts: Array<[string, string]> = [
    ["Confidence", confidencePct(row.confidence) || "—"],
    ["Category", row.category || "—"],
    ["Suspicious", row.suspicious ? "Yes" : "No"],
    ["Upgraded (uncertain)", row.upgraded ? "Yes" : "No"],
    ["Decided by", decidedByText(row)],
  ];
  if (row.skip_reason) facts.splice(1, 0, ["Skipped because", row.skip_reason]);
  return facts;
}

/** One event's one-line summary from its kind and detail (03 §3.8); the detail is data, so text only. */
export function eventSummary(event: Pick<ItemEvent, "kind" | "detail">): string {
  const detail = event.detail ?? {};
  const parts = Object.entries(detail)
    .filter(([, value]) => value !== null && value !== undefined && value !== "")
    .map(([key, value]) => `${key}: ${typeof value === "object" ? JSON.stringify(value) : String(value)}`);
  return parts.length ? `${event.kind} — ${parts.join(", ")}` : event.kind;
}

/** `<img>` entries as sent (host + alt) and the counters for the ones skipped, with why. */
export function imageLines(images: ItemDetail["images"]): { sent: ItemImage[]; skipped: Array<[string, number]> } {
  return { sent: images?.sent ?? [], skipped: Object.entries(images?.skipped ?? {}) };
}

/** The per-channel result of the alert: `notify_detail` is a map of channel → outcome. */
export function channelResults(notifyDetail: Record<string, unknown> | null | undefined): Array<[string, string]> {
  if (!notifyDetail) return [];
  return Object.entries(notifyDetail).map(([channel, value]) => [channel,
    typeof value === "string" ? value : typeof value === "object" ? JSON.stringify(value) : String(value)]);
}

/** A diff row as a readable sentence: "Important: Not important → Important". */
export function diffText(field: DecisionDiffField): string {
  return `${field.field}: ${field.from || "(none)"} → ${field.to || "(none)"}`;
}

/** Clip copy for the Copy button; the browser clipboard API is optional in tests and old browsers. */
export async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator?.clipboard?.writeText) { await navigator.clipboard.writeText(text); return true; }
  } catch { /* fall through to the selection fallback */ }
  return false;
}

type Notice = { tone: "ok" | "warn" | "info"; text: string };

const LIST_PATH = "/mail/activity";

function HeadersCard({ row }: { row: ItemDetail }) {
  const from = [row.from_name, row.from_addr].filter(Boolean).join(" <") + (row.from_name && row.from_addr ? ">" : "");
  return <Card title="Message">
    <dl className="facts">
      <div><dt>From</dt><dd>{from || "—"}</dd></div>
      <div><dt>Reply-to</dt><dd>{row.reply_to || "—"}</dd></div>
      <div><dt>To</dt><dd>{row.to_addr || "—"}</dd></div>
      <div><dt>Date</dt><dd>{row.sent_at
        ? <time dateTime={row.sent_at}>{relativeTime(row.sent_at, Date.now())}</time> : "—"}</dd></div>
      <div><dt>Subject</dt><dd>{row.subject || "(no subject)"}</dd></div>
      <div><dt>Message-ID</dt><dd>{row.message_id || "—"}</dd></div>
      <div><dt>Attachments</dt><dd>{row.has_attachments ? "Yes" : "No"}</dd></div>
      <div><dt>Link hosts</dt><dd>{row.link_hosts.length ? row.link_hosts.join(", ") : "None"}</dd></div>
    </dl>
  </Card>;
}

function WhyCard({ row }: { row: ItemDetail }) {
  return <section className={`mt-why ${row.decision}`} aria-labelledby={`why-${row.id}`}>
    <div className="mt-why-head">
      <h2 id={`why-${row.id}`} className="mt-kicker">Why</h2>
      <DecisionPill decision={row.decision}>{decisionBadgeText(row)}</DecisionPill>
      <ConfidenceMeter value={row.confidence} />
      {row.corrected && <Badge tone="accent">Corrected</Badge>}
    </div>
    <p className="mt-why-reason">{row.reason || <span className="helper">No reason was recorded.</span>}</p>
    <dl className="mt-mailbox-facts">
      {whyFacts(row).map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}
    </dl>
  </section>;
}

function AlertCard({ row }: { row: ItemDetail }) {
  const channels = channelResults(row.notify_detail);
  return <Card title="Alert sent" description={actionText(row.action)}>
    {row.notification
      ? <pre className="mt-alert-text">{row.notification}</pre>
      : <p className="helper">No alert text was recorded.</p>}
    {channels.length > 0
      ? <dl className="facts">{channels.map(([channel, result]) =>
        <div key={channel}><dt>{channel}</dt><dd>{result}</dd></div>)}</dl>
      : <p className="helper">No per-channel result was recorded.</p>}
  </Card>;
}

/**
 * The excerpt, collapsed by default. A null/empty excerpt says which it is: a retention-cleared
 * excerpt only once headers were read (`retention` says how long the profile keeps them) and the
 * message is no longer waiting; a message that was never read has none recorded yet.
 */
export function excerptState(row: Pick<ItemDetail, "body_excerpt"> & { state?: ItemDetail["state"] }):
  "present" | "cleared" | "none" {
  if (row.body_excerpt != null && row.body_excerpt !== "") return "present";
  return row.state === "new" || row.state === "processing" ? "none" : "cleared";
}

function ExcerptCard({ row, excerptDays }: { row: ItemDetail; excerptDays?: number }) {
  const [open, setOpen] = useState(false);
  const state = excerptState(row);
  if (state === "none") return <Card title="Body excerpt">
    <p className="helper">No excerpt is recorded yet.</p>
  </Card>;
  return <Card title="Body excerpt">
    {state === "cleared"
      ? <p className="helper">Excerpt cleared after {excerptDays ?? 30} days.</p>
      : <>
        <Button variant="link" aria-expanded={open} onClick={() => setOpen(value => !value)}>
          {open ? "Hide excerpt" : "Show excerpt"}
        </Button>
        {open && <pre style={{ whiteSpace: "pre-wrap", margin: 0 }}>{row.body_excerpt}</pre>}
      </>}
  </Card>;
}

function ImagesCard({ row }: { row: ItemDetail }) {
  const { sent, skipped } = imageLines(row.images);
  return <Card title="Images considered">
    <dl className="facts">
      <div><dt>Sent to the model</dt><dd>{sent.length}</dd></div>
      <div><dt>Skipped</dt><dd>{skipped.reduce((sum, [, count]) => sum + count, 0)}</dd></div>
      {skipped.map(([reason, count]) => <div key={reason}><dt>{reason}</dt><dd>{count}</dd></div>)}
    </dl>
    {sent.length > 0 && <ul>{sent.map(image => <li key={image.n}>
      <span>{image.host}</span>{image.alt && <> — <span className="helper">{image.alt}</span></>}</li>)}</ul>}
  </Card>;
}

function HistoryCard({ row, rerun, onApply, onDiscard, busy }: {
  row: ItemDetail; rerun: Classification | null;
  onApply: (decision: Classification) => void; onDiscard: () => void; busy: boolean;
}) {
  const previous = appliedDecision(row.decisions);
  const diff = rerun ? diffDecisions(previous as DecisionLike, rerun as DecisionLike) : [];
  return <Card title="Decision history">
    {row.decisions.length === 0
      ? <p className="helper">No decision is recorded yet.</p>
      : <ol>{row.decisions.map(decision => <li key={decision.id}>
        <time dateTime={decision.at}>{relativeTime(decision.at, Date.now())}</time>{" "}
        {decision.kind === "rerun" ? "Re-run" : "Initial"}{decision.applied ? " (applied)" : ""} —{" "}
        {decision.important == null ? "no verdict" : decision.important ? "Important" : "Not important"}
        {decision.category && <> · {decision.category}</>}
        {decision.reason && <> — {decision.reason}</>}
      </li>)}</ol>}
    {rerun && <div>
      <h3>Re-run result (not applied)</h3>
      <p>{rerun.reason || "No reason was recorded."}</p>
      <dl className="facts">
        <div><dt>Verdict</dt><dd>{rerun.important ? "Important" : "Not important"}</dd></div>
        <div><dt>Category</dt><dd>{rerun.category || "—"}</dd></div>
        <div><dt>Confidence</dt><dd>{confidencePct(rerun.confidence) || "—"}</dd></div>
      </dl>
      <h3>What changed</h3>
      {diff.length === 0
        ? <p className="helper">No change from the applied decision.</p>
        : <ul>{diff.map(field => <li key={field.field}>{diffText(field)}</li>)}</ul>}
      <div className="button-line">
        <Button variant="primary" busy={busy} onClick={() => onApply(rerun)}>Apply</Button>
        <Button disabled={busy} onClick={onDiscard}>Discard</Button>
      </div>
    </div>}
  </Card>;
}

function EventsCard({ events }: { events: ItemEvent[] }) {
  return <Card title="Timeline">
    {events.length === 0
      ? <p className="helper">No events are recorded.</p>
      : <ol className="mt-timeline">{events.map(event => <li key={event.id}>
        <time dateTime={event.at} title={new Date(event.at).toLocaleString()}>{relativeTime(event.at, Date.now())}</time>
        <span>{eventSummary(event)}</span>
      </li>)}</ol>}
  </Card>;
}

/** The Correct dialog: verdict, note and the optional "also mark unread" (repeating the spec text). */
function CorrectDialog({ busy, markUnreadAllowed, onCancel, onSubmit }: {
  busy: boolean;
  /** Only a dismissed, marked-read item may be marked unread again (06 §6.2). */
  markUnreadAllowed: boolean;
  onCancel: () => void;
  onSubmit: (verdict: "important" | "not_important", note: string, markUnread: boolean) => void;
}) {
  const [verdict, setVerdict] = useState<"important" | "not_important">("important");
  const [note, setNote] = useState("");
  const [markUnread, setMarkUnread] = useState(false);
  const ref = useRef<HTMLElement>(null);
  useEffect(() => { ref.current?.querySelector<HTMLElement>("select, input, button")?.focus(); }, []);
  return <div className="mission-controls-dialog" role="dialog" aria-modal="true" aria-labelledby="correct-title"
    ref={ref as React.RefObject<HTMLDivElement>}>
    <h2 id="correct-title">Correct this decision</h2>
    <Field label="What should it have been?">
      <select value={verdict} onChange={event => setVerdict(event.target.value as "important" | "not_important")}>
        <option value="important">Important</option>
        <option value="not_important">Not important</option>
      </select>
    </Field>
    <TextField label="Note (optional)" value={note} onChange={setNote} maxLength={500} />
    {markUnreadAllowed && <Checkbox label="Also mark the message unread" checked={markUnread}
      onChange={setMarkUnread} hint="Repeats the one allowed -FLAGS write on this message." />}
    <div className="button-line mission-controls-dialog-actions">
      <Button disabled={busy} onClick={onCancel}>Cancel</Button>
      <Button variant="primary" busy={busy} onClick={() => onSubmit(verdict, note.trim(), markUnread)}>Save correction</Button>
    </div>
  </div>;
}

function ActionsCard({ row, busy, onCorrect, onRerun, onRetry, onMarkUnread, onCopy }: {
  row: ItemDetail; busy: string | null;
  onCorrect: () => void; onRerun: () => void; onRetry: () => void; onMarkUnread: () => void; onCopy: () => void;
}) {
  return <Card title="Actions">
    <div className="button-line">
      <Button busy={busy === "correct"} onClick={onCorrect} aria-label="Correct the decision">Correct</Button>
      <Button busy={busy === "rerun"} onClick={onRerun} aria-label="Re-run the classification">Re-run</Button>
      {canRetry(row) && <Button busy={busy === "retry"} onClick={onRetry} aria-label="Retry now">Retry now</Button>}
      {canMarkUnread(row) && <Button busy={busy === "mark-unread"} onClick={onMarkUnread}
        aria-label="Mark the message unread">Mark unread</Button>}
      <Button onClick={onCopy} disabled={!row.message_id} aria-label="Copy the message-id">Copy message-id</Button>
    </div>
  </Card>;
}

/** The whole page body once the item is loaded; actions post and swap in the returned detail. */
export function ItemView({ row, onReload, request, excerptDays }: {
  row: ItemDetail; onReload: (next: ItemDetail) => void; request: PageProps["request"]; excerptDays?: number;
}) {
  const [notice, setNotice] = useState<Notice | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [correcting, setCorrecting] = useState(false);
  const [rerun, setRerun] = useState<Classification | null>(null);

  async function post(label: string, path: string, body?: object) {
    setBusy(label);
    setNotice(null);
    try {
      const next = await request<ItemDetail>(path, body !== undefined ? body : {});
      setNotice({ tone: "ok", text: `${label === "correct" ? "Correction" : label === "retry" ? "Retry" : "Message"} saved.` });
      onReload(next);
      return next;
    } catch (error) {
      setNotice({ tone: "warn", text: problemText(error) });
      return undefined;
    } finally {
      setBusy(null);
    }
  }

  async function correct(verdict: "important" | "not_important", note: string, markUnread: boolean) {
    const next = await post("correct", `/mail-triage/items/${row.id}/correct`, {
      verdict, note: note || undefined, mark_unread: markUnread || undefined,
    });
    if (next) setCorrecting(false);
  }

  async function runRerun() {
    setBusy("rerun");
    setNotice(null);
    setRerun(null);
    try {
      const decision = await request<Classification>(`/mail-triage/items/${row.id}/rerun`, {});
      setRerun(decision);
    } catch (error) {
      setNotice({ tone: "warn", text: problemText(error) });
    } finally {
      setBusy(null);
    }
  }

  async function apply(decision: Classification) {
    const next = await post("apply", `/mail-triage/items/${row.id}/decisions/${decision.id}/apply`);
    if (next) setRerun(null);
  }

  function discard() {
    setRerun(null);
    setNotice({ tone: "info", text: "Re-run result discarded; nothing was applied." });
  }

  async function copy() {
    if (!row.message_id) return;
    const copied = await copyText(row.message_id);
    setNotice(copied
      ? { tone: "ok", text: "Message-id copied." }
      : { tone: "warn", text: "Copying is not available here; select the message-id and copy it." });
  }

  const sender = row.from_name || row.from_addr || "Unknown sender";
  return <>
    <p><Link to={LIST_PATH}>← Back to Activity</Link></p>
    <header className="mt-item-head">
      <p className="mt-item-subject">{row.subject || "(no subject)"}</p>
      <p className="mt-item-from">
        <span title={row.from_addr ?? undefined}>{sender}</span>
        {" · "}<time dateTime={row.received_at}>{relativeTime(row.received_at, Date.now())}</time>
        {" · "}{actionText(row.action)}
      </p>
    </header>
    <div aria-live="polite">{notice && <StatusMessage tone={notice.tone === "info" ? "info" : notice.tone}>
      {notice.text}</StatusMessage>}</div>
    <WhyCard row={row} />
    {correcting && <CorrectDialog busy={busy === "correct"} markUnreadAllowed={canMarkUnread(row)}
      onCancel={() => setCorrecting(false)} onSubmit={correct} />}
    <ActionsCard row={row} busy={busy} onCorrect={() => setCorrecting(true)} onRerun={() => void runRerun()}
      onRetry={() => void post("retry", `/mail-triage/items/${row.id}/retry`)}
      onMarkUnread={() => void post("mark-unread", `/mail-triage/items/${row.id}/mark-unread`)}
      onCopy={() => void copy()} />
    <div className="mt-item-grid">
      <div className="mt-item-col">
        <AlertCard row={row} />
        <ExcerptCard row={row} excerptDays={excerptDays} />
        <HistoryCard row={row} rerun={rerun} onApply={decision => void apply(decision)} onDiscard={discard} busy={busy === "apply"} />
      </div>
      <div className="mt-item-col">
        <HeadersCard row={row} />
        <ImagesCard row={row} />
        <EventsCard events={row.events} />
      </div>
    </div>
  </>;
}

type Phase =
  | { kind: "loading" }
  | { kind: "error"; message: string }
  | { kind: "missing" }
  | { kind: "loaded"; row: ItemDetail };

/** The page: loads one item, then hands the body to `ItemView`; a 404 is its own not-found state. */
export function MailTriageItemPage({ request, errors, id }: PageProps & { id: string; current?: unknown }) {
  const [phase, setPhase] = useState<Phase>({ kind: "loading" });
  const [reloadKey, setReloadKey] = useState(0);
  const [excerptDays, setExcerptDays] = useState<number | undefined>(undefined);

  useEffect(() => {
    let active = true;
    setPhase({ kind: "loading" });
    void request<ItemDetail>(`/mail-triage/items/${encodeURIComponent(id)}`).then(row => {
      if (active) setPhase({ kind: "loaded", row });
    }).catch(error => {
      if (!active) return;
      const status = (error as { status?: number }).status;
      setPhase(status === 404 ? { kind: "missing" } : { kind: "error", message: problemText(error) });
    });
    return () => { active = false; };
  }, [request, id, reloadKey]);

  // The retention the excerpt is cleared by comes from the item's profile; a failure falls back
  // to the default and never blocks the item itself.
  const profileId = phase.kind === "loaded" ? phase.row.profile_id : null;
  useEffect(() => {
    if (profileId == null) return;
    let active = true;
    void request<Profile>(`/mail-triage/profiles/${profileId}`).then(profile => {
      if (active) setExcerptDays(profile.excerpt_retention_days);
    }).catch(() => undefined);
    return () => { active = false; };
  }, [request, profileId]);

  const frame = (body: ReactNode) => <Page title="Mail" blurb="One message: why Postmaster decided what it did.">
    <MailTriageFrame active="activity" />
    {body}
  </Page>;

  if (phase.kind === "missing") return frame(
    <EmptyState title="Message not found" actions={<Button onClick={() => navigate(LIST_PATH)}>Back to Activity</Button>}>
      This message does not exist or belongs to a mailbox you cannot see.
    </EmptyState>);
  if (phase.kind === "error") return frame(<Section title="Message">
    <StatusMessage tone="error">Could not load the message: {phase.message}{" "}
      <Button onClick={() => setReloadKey(key => key + 1)}>Try again</Button></StatusMessage>
  </Section>);
  return frame(<Section title={phase.kind === "loaded" ? `Message ${phase.row.id}` : `Message ${id}`}>
    {phase.kind === "loading"
      ? <HexLoader label="Loading the message" />
      : <ItemView row={phase.row} request={request} excerptDays={excerptDays}
        onReload={row => setPhase({ kind: "loaded", row })} />}
  </Section>);
}
