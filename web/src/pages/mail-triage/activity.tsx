// Mail triage › Activity (07 §7.3): every message Postmaster handled, newest first.
// Data: GET /mail-triage/items?…filters (keyset on (created_at, id) desc). Filters live in the URL
// query through MT-24's filtersToQuery/queryToFilters; "Load more" sends the last page's
// next_cursor. While the tab is visible a 15 s poll asks for items newer than the first page's
// newest row (`since=<cursor>`) instead of refetching the whole list; the console's Hive event
// stream has no Mail triage event kind, so the poll is the live-update mechanism here.
import { useCallback, useEffect, useRef, useState } from "react";

import type { PageProps } from "../../lib/api";
import { problemText } from "./item";
import { categoryLabel, ConfidenceMeter, DecisionPill } from "./charts";
import { relativeTime } from "../../lib/hive-view";
import { filtersToQuery, queryToFilters, type TriageFilters } from "../../lib/mail-triage-view";
import type {
  DecisionKind, ItemAction, ItemPage, ItemState, ItemSummary, Profile,
} from "../../lib/mail-triage-types";
import { Link, navigate, type RouteState } from "../../lib/router";
import {
  Badge, Button, Card, DataTable, EmptyState, Field, HexLoader, Page, Section, SelectField, StatusMessage,
  Tabs, type Column, type Option, type TabItem,
} from "../../ui";

/** What the Badge component offers; the pages keep their own map so neither imports the other. */
type BadgeTone = "muted" | "ok" | "warn" | "bad" | "info" | "accent";

/** How often a visible Activity tab asks for new items (07 §7.3). */
export const POLL_MS = 15_000;
/** One page's size; the server caps it at 100 (05 §5.1). */
export const PAGE_SIZE = 50;
const SEARCH_DELAY_MS = 300;

/** The frame (heading + tabs), shared with the item detail through `mail-triage/item.tsx`. */
export function MailTriageFrame({ active, query = "" }: {
  active: "mailbox" | "postmaster" | "activity" | "sent" | "settings"; query?: string;
}) {
  const tabs: TabItem[] = [
    { id: "mailbox", label: "Mailbox", to: "/mail" },
    { id: "postmaster", label: "Postmaster", to: "/mail/postmaster" },
    { id: "activity", label: "Activity", to: `/mail/activity${query}` },
    { id: "sent", label: "Sent", to: "/mail/sent" },
    // Without an id the Settings route lists profiles and creates the first one (MT-27).
    { id: "settings", label: "Settings", to: "/mail/settings" },
  ];
  return <Tabs tabs={tabs} active={active} label="Mail sections" />;
}

const DECISION_OPTIONS: readonly Option[] = [
  { value: "", label: "Any decision" },
  { value: "important", label: "Important" },
  { value: "upgraded", label: "Uncertain → important" },
  { value: "not_important", label: "Not important" },
  { value: "deferred", label: "Deferred" },
  { value: "skipped", label: "Skipped" },
  { value: "pending", label: "Processing" },
];

const CATEGORIES = [
  "security", "financial", "work", "personal", "health", "appointment", "delivery",
  "infrastructure", "marketing", "newsletter", "social", "spam", "other",
] as const;

const ACTION_OPTIONS: readonly Option[] = [
  { value: "", label: "Any action" },
  { value: "notified", label: "Notified" },
  { value: "notified_failed", label: "Alert failed" },
  { value: "marked_read", label: "Marked read" },
  { value: "none", label: "Left unread" },
  { value: "dry_run", label: "Dry run" },
];

const STATE_OPTIONS: readonly Option[] = [
  { value: "", label: "Any state" },
  { value: "new", label: "New" },
  { value: "processing", label: "Processing" },
  { value: "retry_wait", label: "Retry wait" },
  { value: "classified", label: "Classified" },
  { value: "done", label: "Done" },
  { value: "deferred", label: "Deferred" },
  { value: "skipped", label: "Skipped" },
];

const CORRECTED_OPTIONS: readonly Option[] = [
  { value: "", label: "Corrected or not" },
  { value: "true", label: "Corrected only" },
  { value: "false", label: "Not corrected" },
];

export const DECISION_TONE: Record<DecisionKind, BadgeTone> = {
  important: "ok", upgraded: "warn", not_important: "muted", deferred: "bad", skipped: "info", pending: "info",
};

/** The decision as 07 §7.3's badge: Important / Not important / Uncertain → important / … ; dry run on top. */
export function decisionBadgeText(row: Pick<ItemSummary, "decision" | "action">): string {
  if (row.action === "dry_run") return "Dry run";
  switch (row.decision) {
    case "important": return "Important";
    case "not_important": return "Not important";
    case "upgraded": return "Uncertain → important";
    case "deferred": return "Deferred";
    case "skipped": return "Skipped";
    default: return "Processing";
  }
}

/** The action column text: Notified ✓ / ✗, Marked read, Left unread, Dry run. */
export function actionText(action: ItemAction | null): string {
  switch (action) {
    case "notified": return "Notified ✓";
    case "notified_failed": return "Notified ✗";
    case "marked_read": return "Marked read";
    case "dry_run": return "Dry run";
    case "none": return "Left unread";
    default: return "—";
  }
}

/** Who decided: the model's name, the rule that matched, the trusted-sender safeguard, or the kind. */
export function decidedByText(row: Pick<ItemSummary, "decided_by" | "model_name">): string {
  const by = row.decided_by ?? "";
  if (by.startsWith("rule:")) return `Rule ${by.slice(5)}`;
  if (by === "trusted_sender") return "Trusted sender";
  if (row.model_name) return row.model_name;
  return by || "—";
}

/** The newest row's `received_at` as the poll's `since`: the API compares ISO-8601 instants. */
export function sinceCursor(rows: readonly ItemSummary[]): string | null {
  return rows[0]?.received_at ?? null;
}

/** A UTC midnight day boundary, so every row of that day is included (the API compares instants). */
export function dayStart(day: string): string | undefined {
  return /^\d{4}-\d{2}-\d{2}$/.test(day) ? `${day}T00:00:00.000Z` : undefined;
}

export function dayEnd(day: string): string | undefined {
  return /^\d{4}-\d{2}-\d{2}$/.test(day) ? `${day}T23:59:59.999Z` : undefined;
}

/** The date input's value: the first ten characters of a stored instant, which is its UTC day. */
export function dayInput(value: string | undefined): string {
  return value ? value.slice(0, 10) : "";
}

/** The Activity path for a filter set, cursor dropped when the filters change. */
export function activityPath(filters: TriageFilters): string {
  const { cursor: _cursor, ...rest } = filters;
  return `/mail/activity${filtersToQuery(rest)}`;
}

function decisionColumns(now: number): readonly Column<ItemSummary>[] {
  return [
    { key: "received_at", header: "Received",
      render: row => <time dateTime={row.received_at} title={new Date(row.received_at).toLocaleString()}>
        {relativeTime(row.received_at, now)}</time> },
    { key: "from", header: "From", render: row => <span className="mt-from">
      <strong>{row.from_name || row.from_addr || "—"}</strong>
      {row.from_name && row.from_addr && <small>{row.from_addr}</small>}
    </span> },
    { key: "subject", header: "Subject", render: row => <span className="mt-subject-cell">
      <span>{row.subject || <span className="helper">(no subject)</span>}</span>
      <small>{[row.category ? categoryLabel(row.category) : null, decidedByText(row)].filter(Boolean).join(" · ")}</small>
    </span> },
    { key: "decision", header: "Decision", render: row =>
      <DecisionPill decision={row.decision}>{decisionBadgeText(row)}</DecisionPill> },
    { key: "confidence", header: "Confidence", render: row => <ConfidenceMeter value={row.confidence} /> },
    { key: "action", header: "Action", render: row => actionText(row.action) },
    { key: "corrected", header: "Corrected", render: row => row.corrected
      ? <Badge tone="accent" title={row.user_verdict ? `You said ${row.user_verdict === "important" ? "important" : "not important"}` : undefined}>Corrected</Badge>
      : "" },
  ];
}

type Phase =
  | { kind: "loading" }
  | { kind: "error"; message: string }
  | { kind: "loaded"; rows: ItemSummary[]; next: string | null };

/** The Activity page: frame, filters, table, Load more and the visible-tab poll. */
export function MailTriageActivityPage({ request, errors, query }: PageProps & { query?: string; current?: RouteState }) {
  const filters = queryToFilters(query);
  const [phase, setPhase] = useState<Phase>({ kind: "loading" });
  const [profiles, setProfiles] = useState<Profile[] | null>(null);
  const [more, setMore] = useState(false);
  const [pollError, setPollError] = useState<string | null>(null);
  const [search, setSearch] = useState(filters.q ?? "");
  const [reloadKey, setReloadKey] = useState(0);
  const live = useRef<{ rows: ItemSummary[]; query: string }>({ rows: [], query: "" });

  // First page: a new filter set (or an explicit reload) replaces everything and drops the cursor.
  useEffect(() => {
    let active = true;
    setPhase({ kind: "loading" });
    const first: TriageFilters = { ...filters, limit: PAGE_SIZE };
    delete first.cursor;
    void request<ItemPage>(`/mail-triage/items${filtersToQuery(first)}`).then(value => {
      if (!active) return;
      live.current = { rows: value.items, query: query ?? "" };
      setPhase({ kind: "loaded", rows: value.items, next: value.next_cursor });
    }).catch(error => { if (active) setPhase({ kind: "error", message: problemText(error) }); });
    return () => { active = false; };
    // `query` is the single source of the filters (it is the URL), so it is the dependency.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [request, query, reloadKey]);

  // The profile names for the filter's select; a failure just leaves "All mailboxes".
  useEffect(() => {
    let active = true;
    void request<Profile[]>("/mail-triage/profiles").then(value => {
      if (active) setProfiles(Array.isArray(value) ? value : []);
    }).catch(() => { if (active) setProfiles([]); });
    return () => { active = false; };
  }, [request]);

  // Live update: every 15 s while the tab is visible, ask only for rows newer than the newest shown.
  useEffect(() => {
    if (typeof document === "undefined") return;
    const tick = () => {
      if (document.visibilityState !== "visible") return;
      const { rows, query: seen } = live.current;
      if (seen !== (query ?? "") || rows.length === 0) return;
      const cursor = sinceCursor(rows);
      if (!cursor) return;
      const next: TriageFilters = { ...filters, since: cursor, limit: PAGE_SIZE };
      delete next.cursor;
      void request<ItemPage>(`/mail-triage/items${filtersToQuery(next)}`).then(value => {
        // Any successful poll clears the last failure, even when it brings no new row.
        setPollError(null);
        if (!value.items.length || live.current.query !== seen) return;
        // `since` is a coarse instant, so dedupe on the id: the boundary row is fetched again.
        const known = new Set(live.current.rows.map(row => row.id));
        const fresh = value.items.filter(row => !known.has(row.id));
        if (!fresh.length) return;
        const rolled = [...fresh, ...live.current.rows].sort((a, b) =>
          Date.parse(b.received_at) - Date.parse(a.received_at) || b.id - a.id);
        live.current.rows = rolled;
        setPhase(current => current.kind === "loaded" ? { kind: "loaded", rows: rolled, next: current.next } : current);
      }).catch(error => setPollError(problemText(error)));
    };
    const timer = setInterval(tick, POLL_MS);
    return () => clearInterval(timer);
    // `filters` is derived from `query`, which is already a dependency.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [request, query]);

  // The text box waits for a pause before it rewrites the URL.
  useEffect(() => {
    if (search === (filters.q ?? "")) return;
    const timer = setTimeout(() => apply({ ...filters, q: search || undefined }), SEARCH_DELAY_MS);
    return () => clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [search]);

  const apply = useCallback((next: TriageFilters) => {
    navigate(activityPath(next));
  }, []);

  async function loadMore() {
    if (phase.kind !== "loaded" || !phase.next) return;
    setMore(true);
    try {
      const next: TriageFilters = { ...filters, cursor: phase.next, limit: PAGE_SIZE };
      const value = await request<ItemPage>(`/mail-triage/items${filtersToQuery(next)}`);
      live.current.rows = [...live.current.rows, ...value.items];
      setPhase({ kind: "loaded", rows: live.current.rows, next: value.next_cursor });
    } catch (error) {
      setPollError(problemText(error));
    } finally {
      setMore(false);
    }
  }

  const queryForTabs = filtersToQuery(filters);
  const now = Date.now();
  const profileOptions: Option[] = [
    { value: "", label: "All mailboxes" },
    ...(profiles ?? []).map(profile => ({ value: String(profile.id), label: profile.name })),
  ];
  const categoryOptions: Option[] = [
    { value: "", label: "Any category" },
    ...CATEGORIES.map(value => ({ value, label: value.charAt(0).toUpperCase() + value.slice(1) })),
  ];
  const anyFilter = Boolean(filters.decision || filters.category || filters.action || filters.state
    || filters.corrected !== undefined || filters.q || filters.since || filters.until || filters.profile);

  const filterBar = <Card title="Filters" className="mt-filters">
    <div className="mt-filter-row">
      <SelectField label="Mailbox" value={filters.profile ? String(filters.profile) : ""}
        options={profileOptions} disabled={!profiles}
        onChange={value => apply({ ...filters, profile: value ? Number(value) : undefined })} />
      <SelectField label="Decision" value={filters.decision ?? ""} options={DECISION_OPTIONS}
        onChange={value => apply({ ...filters, decision: (value || undefined) as DecisionKind | undefined })} />
      <SelectField label="Category" value={filters.category ?? ""} options={categoryOptions}
        onChange={value => apply({ ...filters, category: value || undefined })} />
      <SelectField label="Action" value={filters.action ?? ""} options={ACTION_OPTIONS}
        onChange={value => apply({ ...filters, action: (value || undefined) as ItemAction | undefined })} />
      <SelectField label="State" value={filters.state ?? ""} options={STATE_OPTIONS}
        onChange={value => apply({ ...filters, state: (value || undefined) as ItemState | undefined })} />
      <SelectField label="Corrected" value={filters.corrected === undefined ? "" : String(filters.corrected)}
        options={CORRECTED_OPTIONS}
        onChange={value => apply({ ...filters, corrected: value === "" ? undefined : value === "true" })} />
      <Field label="Sender or subject" hint="Filters on the sender and the subject.">
        <input type="search" value={search} onChange={event => setSearch(event.target.value)} />
      </Field>
      <Field label="Received from">
        <input type="date" value={dayInput(filters.since)}
          onChange={event => apply({ ...filters, since: dayStart(event.target.value) })} />
      </Field>
      <Field label="Received until">
        <input type="date" value={dayInput(filters.until)}
          onChange={event => apply({ ...filters, until: dayEnd(event.target.value) })} />
      </Field>
      {anyFilter && <Button onClick={() => { setSearch(""); navigate("/mail/activity"); }}>Clear filters</Button>}
    </div>
  </Card>;

  const body = phase.kind === "loading"
    ? <HexLoader label="Loading the activity" />
    : phase.kind === "error"
      ? <StatusMessage tone="error">Could not load the activity: {phase.message}{" "}
        <Button onClick={() => setReloadKey(key => key + 1)}>Try again</Button></StatusMessage>
      : phase.rows.length === 0
        ? <EmptyState title={anyFilter ? "No messages match these filters" : "No messages yet"}>
          {anyFilter
            ? "Clear a filter or widen the date range to see more."
            : "Messages Postmaster handles appear here, newest first, with what it decided and why."}
        </EmptyState>
        : <>
          <DataTable columns={decisionColumns(now)} rows={phase.rows} rowKey={() => undefined}
            onRowClick={row => navigate(`/mail/items/${row.id}`)}
            actions={row => <Link to={`/mail/items/${row.id}`}
              aria-label={`Open ${row.subject || `message ${row.id}`}`}>Open</Link>} />
          {phase.next && <div className="button-line">
            <Button busy={more} onClick={() => void loadMore()}>Load more</Button>
          </div>}
        </>;

  return <Page title="Mail" blurb="Every message Postmaster handled, what it decided and why.">
    <MailTriageFrame active="activity" query={queryForTabs} />
    <Section title="Activity" className="mt-activity">
      {filterBar}
      <div aria-live="polite">
        {pollError && <StatusMessage tone="warn">Could not refresh the list: {pollError}</StatusMessage>}
      </div>
      {body}
    </Section>
  </Page>;
}
