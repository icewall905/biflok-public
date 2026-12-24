// Mail › Sent tab (04 §4.4, MC-20): what Biflok sent for you, newest first.
// Data: GET /mail/sent?limit=50 (&before_id= for Load more) → [SentMail]; `text` is null on list
// rows and `body_excerpt` is shown as plain text. For Postmaster replies the instruction is shown
// too (04 §4.4). Sent rows are mail data: every field and excerpt renders as React text, never as
// markup.
import { useEffect, useState } from "react";

import { query, type PageProps } from "../../lib/api";
import type { MailSent } from "../../lib/mail-triage-types";
import {
  SENT_PAGE_SIZE, sentComposedBy, sentErrorText, sentKindLabel, sentLine, sentOriginLabel,
  sentStatusLabel, sentStatusTone, sentWhen,
} from "../../lib/mail-triage-view";
import { Badge, Button, Card, DataTable, HexLoader, Page, StatusMessage, type Column } from "../../ui";
import { MailTriageFrame } from "./activity";
import { problemText } from "./item";

/** The status badge plus the fixed 03 §3.7 words when a row carries an error code. */
function SentStatus({ row }: { row: MailSent }) {
  return <>
    <Badge tone={sentStatusTone(row.status)}>{sentStatusLabel(row.status)}</Badge>
    {row.error && <small className="field-hint" title={row.error}> {sentErrorText(row.error)}</small>}
  </>;
}

/** The Sent table's columns (04 §4.4): when, to, subject, kind, origin, composed by, status, saved. */
export const sentColumns: readonly Column<MailSent>[] = [
  { key: "when", header: "When",
    render: row => <time dateTime={row.created_at ?? undefined} title={row.created_at ?? undefined}>
      {sentWhen(row.created_at)}</time>,
    text: row => sentWhen(row.created_at) },
  { key: "to", header: "To", render: row => sentLine(row), text: row => sentLine(row) },
  { key: "subject", header: "Subject", render: row => row.subject || "(no subject)",
    text: row => row.subject || "(no subject)" },
  { key: "kind", header: "Kind", render: row => sentKindLabel(row.kind) },
  { key: "origin", header: "Origin", render: row => sentOriginLabel(row.origin) },
  { key: "composed_by", header: "Composed by", render: row => sentComposedBy(row.composed_by) },
  { key: "status", header: "Status", render: row => <SentStatus row={row} />,
    text: row => row.error ? `${sentStatusLabel(row.status)} — ${sentErrorText(row.error)}`
      : sentStatusLabel(row.status) },
  { key: "saved", header: "Saved to Sent", render: row => row.saved_to_sent ? "Yes" : "No",
    text: row => row.saved_to_sent ? "Yes" : "No" },
];

/** The Sent list table, exported so its columns render in static SSR tests. */
export function SentTable({ rows, onSelect }: { rows: readonly MailSent[]; onSelect?: (row: MailSent) => void }) {
  return <DataTable columns={sentColumns} rows={rows} rowKey={row => row.id ?? `${row.created_at}:${row.subject}`}
    onRowClick={onSelect} empty="No mail has been sent yet." className="mail-sent-table" />;
}

/** One sent row's detail: excerpt as plain text and, for Postmaster replies, the instruction. */
export function SentDetail({ row }: { row: MailSent }) {
  const error = row.error ? sentErrorText(row.error) : null;
  return <Card className="mail-detail-card" title={row.subject || "(no subject)"} description={sentWhen(row.created_at)}>
    <dl className="mail-headers">
      <div><dt>To</dt><dd>{sentLine(row)}</dd></div>
      <div><dt>Kind</dt><dd>{sentKindLabel(row.kind)}</dd></div>
      <div><dt>Origin</dt><dd>{sentOriginLabel(row.origin)}</dd></div>
      <div><dt>Composed by</dt><dd>{sentComposedBy(row.composed_by)}</dd></div>
      <div><dt>Status</dt><dd><SentStatus row={row} /></dd></div>
      <div><dt>Saved to Sent</dt><dd>{row.saved_to_sent ? "Yes" : "No"}</dd></div>
      {row.error && <div><dt>Error</dt><dd>{error}<small className="field-hint"> {row.error}</small></dd></div>}
    </dl>
    <section className="mail-detail-section">
      <h3>Excerpt</h3>
      {row.body_excerpt
        ? <pre className="mail-text" style={{ whiteSpace: "pre-wrap", wordBreak: "break-word", margin: 0 }}>
          {row.body_excerpt}</pre>
        : <p className="helper">No excerpt</p>}
    </section>
    {row.composed_by === "postmaster" && <section className="mail-detail-section">
      <h3>Instruction</h3>
      {row.instruction
        ? <pre className="mail-text" style={{ whiteSpace: "pre-wrap", wordBreak: "break-word", margin: 0 }}>
          {row.instruction}</pre>
        : <p className="helper">No instruction kept.</p>}
    </section>}
  </Card>;
}

/** The Sent tab: GET /mail/sent newest first, row selection opens the detail card, Load more pages. */
export function SentPage({ request, errors }: PageProps) {
  const [rows, setRows] = useState<MailSent[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState<MailSent | null>(null);
  const [moreBusy, setMoreBusy] = useState(false);
  const [moreError, setMoreError] = useState<string | null>(null);
  const [hasMore, setHasMore] = useState(false);

  useEffect(() => {
    let active = true;
    setError(null);
    setRows(null);
    setSelected(null);
    setMoreError(null);
    void request<MailSent[]>(`/mail/sent${query({ limit: SENT_PAGE_SIZE })}`).then(list => {
      if (!active) return;
      setRows(list);
      setHasMore(list.length === SENT_PAGE_SIZE);
    }).catch(err => {
      if (!active) return;
      setError(problemText(err));
      setRows([]);
      errors(err);
    });
    return () => { active = false; };
  }, [request, errors]);

  function loadMore() {
    const last = rows && rows.length ? rows[rows.length - 1].id : null;
    if (last == null || moreBusy) return;
    setMoreBusy(true);
    setMoreError(null);
    void request<MailSent[]>(`/mail/sent${query({ limit: SENT_PAGE_SIZE, before_id: last })}`).then(list => {
      setRows(current => [...(current ?? []), ...list]);
      setHasMore(list.length === SENT_PAGE_SIZE);
    }).catch(err => setMoreError(problemText(err))).finally(() => setMoreBusy(false));
  }

  return <Page title="Mail">
    <MailTriageFrame active="sent" />
    <div className="mail-workspace mail-sent-workspace">
      <section className="mail-panel mail-sent-panel" aria-label="Sent mail">
        <header className="mail-panel-head">
          <div>
            <h2>Sent</h2>
            <p className="helper">What Biflok sent for you, newest first.</p>
          </div>
        </header>
        {error
          ? <StatusMessage tone="error">Could not load the sent mail: {error}</StatusMessage>
          : rows === null
            ? <div className="mail-state"><HexLoader label="Loading the sent mail" /></div>
            : <>
              <SentTable rows={rows} onSelect={setSelected} />
              {moreError && <StatusMessage tone="warn">Could not load more sent mail: {moreError}</StatusMessage>}
              {hasMore && <div className="button-line mail-more-line">
                <Button busy={moreBusy} disabled={moreBusy} onClick={loadMore}>Load more</Button>
              </div>}
            </>}
      </section>
      {selected && <aside className="mail-sent-detail" aria-label="Sent message details">
        <SentDetail row={selected} />
      </aside>}
    </div>
  </Page>;
}
