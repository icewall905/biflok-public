// Monitoring › Turns: every turn in one list, with search, filters, follow-up marks and export.
import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { APIError, api, query } from "../lib/api";
import { STORAGE_KEYS, readStorageValue, removeStorageValue, writeStorageValue } from "../lib/storage";
import { capitalised, outcome, scopeHint, time, traceScopes, traceSource, turnDate,
  type TraceScope } from "../lib/format";
import { Link, pathFor } from "../lib/router";
import type { Followup, Trace, TurnLabel } from "../lib/types";
import { LabelButtons, reasonLabel, reasonOptions } from "./noise-gate";
import { Badge, Button, Card, EmptyState, Field, NumberField, Page, SelectField, StatusMessage, TextField,
  downloadCsv, toCsv, type Column } from "../ui";

export const turnPageSize = 25;

type TurnFilters = {
  search: string;
  scope: TraceScope;
  source: string;
  outcome: string;
  minMs: number | null;
  since: string;
  until: string;
  turnId: string;
  markedOnly: boolean;
  silent: string;
  routeReason: string;
  labelled: string;
  excludeStanding: boolean;
};

export const emptyTurnFilters: TurnFilters = {
  search: "", scope: "input", source: "", outcome: "", minMs: null, since: "", until: "", turnId: "", markedOnly: false,
  silent: "", routeReason: "", labelled: "", excludeStanding: true,
};

const sources = [{ value: "api", label: "API turn" }, { value: "stream", label: "Streaming turn" },
  { value: "console", label: "Console" }, { value: "matrix", label: "Matrix" },
  { value: "background", label: "Background reply" }, { value: "agent", label: "Standing task" }];
const outcomes = [{ value: "ok", label: "Complete" }, { value: "failed", label: "Failed" }];
const answers = [{ value: "", label: "Silent and answered" }, { value: "true", label: "Silent" },
  { value: "false", label: "Answered" }];
const labels = [{ value: "", label: "Labelled or not" }, { value: "true", label: "Labelled" },
  { value: "false", label: "Not labelled" }];
const scopes = Object.entries(traceScopes).map(([value, label]) => ({ value, label }));

/** The filters the turns endpoint cannot take narrow the turns already loaded. */
export function filterTurns(rows: readonly Trace[], filters: TurnFilters): Trace[] {
  const min = filters.minMs === null || !Number.isFinite(filters.minMs) ? null : filters.minMs;
  const since = filters.since ? new Date(filters.since) : null;
  const until = filters.until ? new Date(filters.until) : null;
  const turnId = filters.turnId.trim().toLowerCase();
  return rows.filter(row => {
    if (filters.outcome && (row.outcome === "ok") !== (filters.outcome === "ok")) return false;
    if (min !== null && row.duration_ms < min) return false;
    if (since && new Date(row.created_at) < since) return false;
    if (until && new Date(row.created_at) >= until) return false;
    if (turnId && !row.turn_id.toLowerCase().startsWith(turnId)) return false;
    if (filters.markedOnly && !row.followup) return false;
    return true;
  });
}

function followupText(row: Trace) {
  if (!row.followup) return "—";
  return row.followup.comment ? `Marked: ${row.followup.comment}` : "Marked";
}

function gateText(row: Trace) {
  return row.silent === null || row.silent === undefined ? ""
    : `${row.silent ? "Silent" : "Answered"} · ${reasonLabel(row.route_reason)}`;
}

/** What a turn heard, or empty when its messages were not retained. */
const heard = (row: Trace) => row.input?.trim() ?? "";

/** What Biflok said back, or empty when it kept quiet or kept no messages. */
const answered = (row: Trace) => row.output?.trim() ?? "";

type Fact = { key: string; label: string; text: string; hint?: string };

const voiceWords: Record<string, string> = {
  recognized: "Recognised", probable: "Probable", unknown: "Unknown",
};

/** A satellite id the way the household would say it: `assist_satellite.office_office_assist_satellite` → "office". */
function satelliteWords(id: string) {
  const words = id.replace(/^assist_satellite\./, "").replace(/_assist_satellite$/, "").split("_");
  return words.filter((word, index) => word !== words[index - 1]).join(" ");
}

/** Where a turn came from, who it was answered for and what the voice match made of the speaker. */
function originFacts(row: Trace): Fact[] {
  const origin = row.origin;
  if (!origin) return [];
  const facts: Fact[] = [];
  const room = origin.conversation?.replace(/^matrix:/, "") ?? "";
  if (origin.area) {
    facts.push({ key: "from", label: "From", text: `${capitalised(origin.area)} satellite`,
      hint: origin.satellite ?? origin.device });
  } else if (origin.satellite) {
    facts.push({ key: "from", label: "From", text: satelliteWords(origin.satellite), hint: origin.satellite });
  } else if (room) {
    facts.push({ key: "from", label: "From", text: `Matrix ${room.slice(0, 9)}`, hint: room });
  }
  if (origin.person || origin.trust) {
    facts.push({ key: "who", label: "Who",
      text: [origin.person ? capitalised(origin.person) : "No mapped person", origin.trust].filter(Boolean).join(" · "),
      hint: origin.identity ? `Identified by ${origin.identity}` : undefined });
  }
  if (origin.voice) {
    facts.push({ key: "voice", label: "Voice", text: [voiceWords[origin.voice] ?? origin.voice,
      origin.voice_name].filter(Boolean).join(" · ") });
  }
  if (origin.language && origin.language !== "en") {
    facts.push({ key: "language", label: "Language", text: origin.language.toUpperCase() });
  }
  if (origin.shared === "true" && row.source === "matrix") {
    facts.push({ key: "room", label: "Room", text: "Group" });
  }
  return facts;
}

const originText = (row: Trace) => originFacts(row).map(fact => `${fact.label}: ${fact.text}`).join(" · ");

const exportColumns: readonly Column<Trace>[] = [
  { key: "turn", header: "Turn", text: row => row.id },
  { key: "source", header: "Source", text: row => traceSource(row.source) },
  { key: "created_at", header: "Recorded", text: row => row.created_at },
  { key: "outcome", header: "Outcome", text: row => row.outcome },
  { key: "input", header: "Input", text: heard },
  { key: "output", header: "Reply", text: answered },
  { key: "origin", header: "Origin", text: originText },
  { key: "gate", header: "Noise gate", text: gateText },
  { key: "duration_ms", header: "Duration", text: row => row.duration_ms },
  { key: "followup", header: "Follow-up", text: followupText },
];

/** One turn: what it heard first, then how it ran and what the household can do with it. */
function TurnItem({ row, busy, errors, onMark, onLabel }: {
  row: Trace;
  busy: boolean;
  errors: (error: unknown) => void;
  onMark: () => void;
  onLabel: (label: TurnLabel) => void;
}) {
  const message = heard(row);
  const reply = answered(row);
  const facts = originFacts(row);
  const silent = row.silent === null || row.silent === undefined ? null : row.silent;
  return <li className={row.followup ? "turn-item marked" : "turn-item"}>
    <div className="turn-head">
      <Link className="turn-id" to={pathFor("monitor.turn", { turn: String(row.id) })}>#{row.id}</Link>
      <Badge>{traceSource(row.source)}</Badge>
      <time className="turn-when" dateTime={row.created_at}>{turnDate.format(new Date(row.created_at))}</time>
      {silent !== null && <span className="turn-gate" title={row.route_reason ?? undefined}>
        {silent ? <Badge tone="warn">Silent</Badge> : <Badge tone="ok">Answered</Badge>}
        {reasonLabel(row.route_reason)}
      </span>}
      {row.outcome === "ok" ? null : <Badge tone="bad">{outcome(row.outcome)}</Badge>}
      <span className="turn-took">{time(row.duration_ms)}</span>
    </div>
    <p className={message ? "turn-said" : "turn-said missing"} title={message || undefined}>
      {message || "No message saved for this turn."}</p>
    {reply && <p className="turn-reply" title={reply}>
      <span className="turn-reply-label">Reply</span>{reply}</p>}
    {facts.length > 0 && <p className="turn-origin">
      {facts.map(fact => <span className="turn-fact" key={fact.key} title={fact.hint}>
        <span className="turn-fact-label">{fact.label}</span>{fact.text}</span>)}
    </p>}
    <div className="turn-actions">
      {row.followup && <span className="turn-note" title={row.followup.comment ?? "Marked"}>
        {row.followup.comment ? `Marked · ${row.followup.comment}` : "Marked for follow-up"}</span>}
      {row.voice && <LabelButtons trace={row} errors={errors} onSaved={onLabel} />}
      <Button variant="link" busy={busy} aria-pressed={Boolean(row.followup)} onClick={onMark}>
        {row.followup ? "Remove mark" : "Mark for follow-up"}</Button>
    </div>
  </li>;
}

/** Open Monitoring › Turns with these filters applied, from a tile on another page. */
export function openTurnsWith(filters: Partial<TurnFilters>) {
  writeStorageValue(sessionStorage, STORAGE_KEYS.turnsFilters, JSON.stringify(filters));
}

function handedFilters(): TurnFilters {
  const raw = readStorageValue(sessionStorage, STORAGE_KEYS.turnsFilters);
  removeStorageValue(sessionStorage, STORAGE_KEYS.turnsFilters);
  try { return raw ? { ...emptyTurnFilters, ...JSON.parse(raw) as Partial<TurnFilters> } : emptyTurnFilters; }
  catch { return emptyTurnFilters; }
}

export function TurnsPage({ errors }: { errors: (error: unknown) => void }) {
  const [initial] = useState(handedFilters);
  const [draft, setDraft] = useState(initial);
  const [applied, setApplied] = useState(initial);
  const [rows, setRows] = useState<Trace[]>();
  const [more, setMore] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const latestRead = useRef(0);

  const report = useCallback((error: unknown) => {
    if (error instanceof APIError && error.status === 401) errors(error);
    else setProblem((error as Error).message);
  }, [errors]);

  const read = useCallback(async (filters: TurnFilters, before?: number) => {
    const token = ++latestRead.current;
    const params: Record<string, string | number> = { limit: turnPageSize };
    const term = filters.search.trim();
    if (term) {
      params.search = term;
      params.scope = filters.scope;
    }
    if (before !== undefined) params.before = before;
    if (filters.source) params.source = filters.source;
    else if (filters.excludeStanding) params.exclude_source = "agent";
    if (filters.silent) params.silent = filters.silent;
    if (filters.routeReason) params.route_reason = filters.routeReason;
    if (filters.labelled) params.labelled = filters.labelled;
    const page = await api<Trace[]>("/traces" + query(params));
    if (token !== latestRead.current) return;
    setMore(page.length === turnPageSize);
    setRows(current => before === undefined ? page
      : [...(current ?? []), ...page.filter(row => !(current ?? []).some(other => other.id === row.id))]);
  }, []);

  const refresh = useCallback(async (filters: TurnFilters) => {
    setBusy(true);
    setProblem("");
    try { await read(filters); } catch (error) { report(error); } finally { setBusy(false); }
  }, [read, report]);

  useEffect(() => { void refresh(applied); }, [applied, refresh]);

  async function loadOlder() {
    const last = rows?.at(-1);
    if (!last || busy || !more) return;
    setBusy(true);
    setProblem("");
    try { await read(applied, last.id); } catch (error) { report(error); } finally { setBusy(false); }
  }

  async function toggleMark(row: Trace) {
    setBusy(true);
    setProblem("");
    const replace = (followup: Followup | null) => setRows(current =>
      current?.map(other => other.id === row.id ? { ...other, followup } : other));
    try {
      if (row.followup) {
        await api(`/traces/${row.id}/followup`, undefined, "DELETE");
        replace(null);
      } else {
        replace(await api<Followup>(`/traces/${row.id}/followup`, { comment: null }, "PUT"));
      }
    } catch (error) { report(error); } finally { setBusy(false); }
  }

  const shown = useMemo(() => filterTurns(rows ?? [], applied), [rows, applied]);
  const narrowsLoaded = Boolean(applied.outcome || applied.minMs !== null ||
    applied.since || applied.until || applied.turnId.trim() || applied.markedOnly);

  return <Page title="Turns" actions={
    <Button variant="secondary" busy={busy} onClick={() => void refresh(applied)}>Refresh</Button>
  }>
    <Card title="Find a turn" description="Search saved messages, or narrow the list by how a turn ran.">
      <form className="workbench-filters" onSubmit={(event: FormEvent) => { event.preventDefault(); setApplied({ ...draft }); }}>
        <TextField label="Search turns" value={draft.search} maxLength={160}
          hint={draft.scope === "tags" ? "Source, outcome or saved context." : "Saved message text."}
          onChange={search => setDraft({ ...draft, search })} />
        <SelectField label="Match" value={draft.scope} options={scopes}
          onChange={scope => setDraft({ ...draft, scope: scope as TraceScope })} />
        <SelectField label="Source" value={draft.source} options={[{ value: "", label: "All sources" }, ...sources]}
          onChange={source => setDraft({ ...draft, source })} />
        <SelectField label="Outcome" value={draft.outcome} options={[{ value: "", label: "All outcomes" }, ...outcomes]}
          onChange={outcome => setDraft({ ...draft, outcome })} />
        <NumberField label="Minimum duration (ms)" min={0} step={50} value={draft.minMs}
          onChange={minMs => setDraft({ ...draft, minMs })} />
        <Field label="Recorded from">
          <input type="datetime-local" value={draft.since}
            onChange={event => setDraft({ ...draft, since: event.target.value })} />
        </Field>
        <Field label="Recorded before">
          <input type="datetime-local" value={draft.until}
            onChange={event => setDraft({ ...draft, until: event.target.value })} />
        </Field>
        <TextField label="Turn ID" value={draft.turnId} maxLength={36} spellCheck={false}
          onChange={turnId => setDraft({ ...draft, turnId })} />
        <SelectField label="Answered" value={draft.silent} options={answers}
          onChange={silent => setDraft({ ...draft, silent })} />
        <SelectField label="Why" value={draft.routeReason}
          options={[{ value: "", label: "Any reason" }, ...reasonOptions]}
          onChange={routeReason => setDraft({ ...draft, routeReason })} />
        <SelectField label="Label" value={draft.labelled} options={labels}
          onChange={labelled => setDraft({ ...draft, labelled })} />
        <label className="check">
          <input type="checkbox" checked={draft.excludeStanding} disabled={Boolean(draft.source)}
            onChange={event => setDraft({ ...draft, excludeStanding: event.target.checked })} />
          <span>Exclude standing tasks</span>
        </label>
        <label className="check">
          <input type="checkbox" checked={draft.markedOnly}
            onChange={event => setDraft({ ...draft, markedOnly: event.target.checked })} />
          <span>Only turns marked for follow-up</span>
        </label>
        <div className="button-line">
          <Button variant="primary" type="submit" busy={busy} disabled={busy}>Apply filters</Button>
          <Button variant="secondary" disabled={busy}
            onClick={() => { setDraft(emptyTurnFilters); setApplied(emptyTurnFilters); }}>Clear</Button>
        </div>
      </form>
      <p className="helper">{scopeHint(applied.scope)} Source searches all retained turns. Outcome, duration, dates, turn ID and
        follow-up marks narrow the turns already loaded.</p>
      {problem && <StatusMessage tone="error">{problem}</StatusMessage>}
    </Card>

    <Card title="Turns" description="One turn per item, newest first, each with the message it heard."
      actions={rows ? <>
        {shown.length > 0 && <Button variant="secondary" disabled={busy}
          onClick={() => downloadCsv("biflok-turns", toCsv(exportColumns, shown))}>Download CSV</Button>}
        <Badge>{shown.length} shown</Badge>
      </> : undefined}>
      {!rows ? <p className="helper" role="status">Loading…</p>
        : shown.length === 0 ? <EmptyState title={problem ? "The turns could not be loaded."
          : narrowsLoaded && rows.length ? "No loaded turn matches these filters."
            : applied.search.trim() ? `No turn matches “${applied.search.trim()}”.`
              : applied.source ? `No turns recorded for ${traceSource(applied.source)}.` : "No turns recorded yet."} />
          : <ol className="turn-list">
            {shown.map(row => <TurnItem key={row.id} row={row} busy={busy} errors={errors}
              onMark={() => void toggleMark(row)}
              onLabel={label => setRows(current => current?.map(other => other.id === row.id ? { ...other, label } : other))} />)}
          </ol>}
      {rows && more && <div className="button-line">
        <Button variant="secondary" busy={busy} disabled={busy} onClick={() => void loadOlder()}>Load older turns</Button>
      </div>}
      {shown.length > 0 && <p className="helper">Download CSV writes the turns shown above, message
        included.</p>}
    </Card>
  </Page>;
}
