// Missions list (SW-D06, SOL-19): search, status/limit filters and opaque-cursor paging
// over `GET /admin/api/colony/missions`.
//
// The page owns no data-fetching rules of its own: `useColonyPoll` reads the shared
// `/access` grant, fetches on mount, filter/page change and explicit refresh, aborts a
// superseded query and ignores its late answer. The list has no timer. A malformed 422
// stays an error and is never retried in a loop.
//
// Presentation follows D09's shared `DataState`: loading before the first snapshot,
// Offline when unreachable with no snapshot, the last snapshot kept under a stale label
// after a failed refresh, and an `EmptyResult` for an online empty page. The list interval
// is null, so age alone never marks this page stale.
//
// Paging never invents a reverse cursor, total or page number: advancing sends only the
// server's opaque `next_cursor`, and returning goes back through the cursors this browser
// already used. Rows are keyed by the server's mission ID and nothing calls `focus()`, so
// typing or refreshing cannot move keyboard focus. No result summary or success
// percentage is shown because the summary projection carries neither.

import { useState } from "react";

import type { Request } from "../../lib/api";
import type { MissionMode, MissionStatus, MissionSummary, MissionsPage, MissionsQuery } from "../../lib/colony";
import { capitalised, date } from "../../lib/format";
import { href } from "../../lib/router";
import { useColonyAccess, useColonyPoll } from "../../lib/use-colony-poll";
import { Button, EmptyState, Page, SelectField, TextField } from "../../ui";
import { DataState, EmptyResult, StatusNote, type ColonyDataStateInput } from "../colony/data-state";

/** The server's q bound; the input enforces it and the query slices to it as well. */
export const SEARCH_MAX_LENGTH = 128;
export const LIMIT_DEFAULT = 25;
export const LIMIT_MIN = 1;
export const LIMIT_MAX = 100;
/** Bounded choices keep the limit control inside the server's 1–100 range. */
export const LIMIT_OPTIONS = [10, 25, 50, 100] as const;

/** Every MissionStatus value, in the order SOL-19 lists them. */
export const MISSION_STATUSES: readonly MissionStatus[] = [
  "queued", "running", "awaiting_approval", "succeeded", "partial", "failed", "cancelled", "timed_out",
];

export const MISSION_STATUS_LABELS: Record<MissionStatus, string> = {
  queued: "Queued",
  running: "Running",
  awaiting_approval: "Awaiting approval",
  succeeded: "Succeeded",
  partial: "Partial",
  failed: "Failed",
  cancelled: "Cancelled",
  timed_out: "Timed out",
};

const statusSet = new Set<string>(MISSION_STATUSES);

export const MISSION_STATUS_OPTIONS: readonly { value: string; label: string }[] = [
  { value: "", label: "All statuses" },
  ...MISSION_STATUSES.map(status => ({ value: status, label: MISSION_STATUS_LABELS[status] })),
];

/** All the filter and cursor state the list keeps in the browser. */
export type MissionListState = {
  q: string;
  status: MissionStatus | "";
  limit: number;
  /** The opaque cursor for the page on screen; null is the first page. */
  cursor: string | null;
  /** Cursors already visited in this filter session; index 0 is always null. */
  stack: (string | null)[];
};

export type MissionFilterPatch = {
  q?: string;
  status?: MissionStatus | "";
  limit?: number;
};

export function initialMissionListState(): MissionListState {
  return { q: "", status: "", limit: LIMIT_DEFAULT, cursor: null, stack: [null] };
}

/** Bound the raw search field to the server's 128-character maximum. */
export function searchInput(value: string | null | undefined): string {
  return (value ?? "").slice(0, SEARCH_MAX_LENGTH);
}

/** Clamp a limit to 1–100; a missing or non-numeric value falls back to the default 25. */
export function clampLimit(value: number | string | null | undefined): number {
  const numeric = typeof value === "string" ? Number(value) : value;
  if (typeof numeric !== "number" || !Number.isFinite(numeric)) return LIMIT_DEFAULT;
  return Math.min(LIMIT_MAX, Math.max(LIMIT_MIN, Math.round(numeric)));
}

function validStatus(value: string | null | undefined): MissionStatus | "" {
  return typeof value === "string" && statusSet.has(value) ? value as MissionStatus : "";
}

/**
 * Change search, status or limit. Any real filter change resets the cursor and the
 * visited-page stack, because an opaque cursor belongs to the query that returned it.
 */
export function changeMissionFilters(state: MissionListState, patch: MissionFilterPatch): MissionListState {
  const next: MissionListState = { ...state };
  if (patch.q !== undefined) next.q = searchInput(patch.q);
  if (patch.status !== undefined) next.status = validStatus(patch.status);
  if (patch.limit !== undefined) next.limit = clampLimit(patch.limit);
  const changed = next.q !== state.q || next.status !== state.status || next.limit !== state.limit;
  if (!changed) return state;
  return { ...next, cursor: null, stack: [null] };
}

/** The query the hook sends; unset filters become null and are dropped by colony.ts. */
export function missionFilters(state: MissionListState): MissionsQuery {
  const q = (state.q ?? "").trim().slice(0, SEARCH_MAX_LENGTH);
  return {
    status: state.status === "" ? null : state.status,
    q: q === "" ? null : q,
    limit: clampLimit(state.limit),
    cursor: state.cursor,
  };
}

/** Advance only with a non-empty server `next_cursor`; null or blank never invents a page. */
export function advanceMissionPage(state: MissionListState, nextCursor: string | null): MissionListState {
  if (typeof nextCursor !== "string" || nextCursor.length === 0) return state;
  return { ...state, cursor: nextCursor, stack: [...state.stack, nextCursor] };
}

/** Go back one visited cursor; the first page has nothing before it. */
export function previousMissionPage(state: MissionListState): MissionListState {
  if (state.stack.length <= 1) return state;
  const stack = state.stack.slice(0, -1);
  return { ...state, stack, cursor: stack[stack.length - 1] ?? null };
}

/** Return to the first page and forget later cursors. */
export function firstMissionPage(state: MissionListState): MissionListState {
  if (state.stack.length <= 1 && state.cursor === null) return state;
  return { ...state, cursor: null, stack: [null] };
}

/** A shadow mission has no goal; SOL-19 displays it as "Research observation". */
export function missionGoal(mission: Pick<MissionSummary, "goal">): string {
  const goal = mission.goal;
  return typeof goal === "string" && goal.trim() !== "" ? goal : "Research observation";
}

export function missionStatusLabel(status: MissionStatus): string {
  return MISSION_STATUS_LABELS[status] ?? capitalised(status.replaceAll("_", " "));
}

const MODE_LABELS: Record<string, string> = { read_only: "Read only", shadow: "Shadow" };

export function missionModeLabel(mode: MissionMode): string {
  return MODE_LABELS[mode as string] ?? capitalised(String(mode).replaceAll("_", " "));
}

export function missionDetailHref(missionId: string): string {
  return href(`/missions/${encodeURIComponent(missionId)}`);
}

export function missionResultsSummary(data: Pick<MissionsPage, "items" | "next_cursor">): string {
  const count = data.items.length;
  const nextCursor = typeof data.next_cursor === "string" && data.next_cursor.length > 0
    ? data.next_cursor : null;
  return `Showing ${count} ${count === 1 ? "mission" : "missions"}${nextCursor !== null ? " · more results available" : ""}`;
}

function formatMissionTime(value: string): string {
  const parsed = Date.parse(value);
  return Number.isFinite(parsed) ? date.format(new Date(parsed)) : value;
}

export type MissionsPollState = ColonyDataStateInput & { data?: MissionsPage | null };

export type MissionsViewProps = {
  /** The state `useColonyPoll` publishes, optionally with a pinned clock in tests. */
  poll: MissionsPollState;
  list: MissionListState;
  onFilters: (patch: MissionFilterPatch) => void;
  onNext: (cursor: string | null) => void;
  onPrevious: () => void;
  onFirst: () => void;
  onRefresh: () => void;
  /** True when the shared access answer withholds the missions capability. */
  denied?: boolean;
  /** Clock seam for tests; pages never pass it. */
  now?: number;
};

function MissionResults({ data, list, onNext, onPrevious, onFirst }: {
  data: MissionsPage;
  list: MissionListState;
  onNext: (cursor: string | null) => void;
  onPrevious: () => void;
  onFirst: () => void;
}) {
  const nextCursor = typeof data.next_cursor === "string" && data.next_cursor.length > 0
    ? data.next_cursor : null;
  const hasPrevious = list.stack.length > 1;
  return <>
    <p className="missions-count">{missionResultsSummary(data)}</p>
    <div className="table-wrap missions-table-wrap">
      <table className="missions-table">
        <caption className="visually-hidden">Missions you own, newest first</caption>
        <thead>
          <tr>
            <th scope="col">Mission</th>
            <th scope="col">Status</th>
            <th scope="col">Mode</th>
            <th scope="col">Created</th>
            <th scope="col">Updated</th>
            <th scope="col">Finished</th>
          </tr>
        </thead>
        <tbody>
          {data.items.map(mission => <tr key={mission.id}>
            <td className="missions-goal">
              <a href={missionDetailHref(mission.id)}>{missionGoal(mission)}</a>
            </td>
            <td className="missions-status">{missionStatusLabel(mission.status)}</td>
            <td className="missions-mode">{missionModeLabel(mission.mode)}</td>
            <td><time dateTime={mission.created_at}>{formatMissionTime(mission.created_at)}</time></td>
            <td><time dateTime={mission.updated_at}>{formatMissionTime(mission.updated_at)}</time></td>
            <td>{mission.finished_at
              ? <time dateTime={mission.finished_at}>{formatMissionTime(mission.finished_at)}</time>
              : <span className="missions-unfinished">Not finished</span>}</td>
          </tr>)}
        </tbody>
      </table>
    </div>
    {(hasPrevious || nextCursor !== null) && <nav className="missions-pagination" aria-label="Mission pages">
      {hasPrevious && <Button variant="secondary" onClick={onFirst}>First page</Button>}
      {hasPrevious && <Button variant="secondary" onClick={onPrevious}>Previous page</Button>}
      {nextCursor !== null && <Button variant="secondary" onClick={() => onNext(nextCursor)}>Next page</Button>}
    </nav>}
  </>;
}

/** The list's rendered markup, separated from the hook so every state is SSR-testable. */
export function MissionsView({
  poll, list, onFilters, onNext, onPrevious, onFirst, onRefresh, denied = false, now,
}: MissionsViewProps) {
  const data = poll.data ?? null;
  const summary = denied || data === null
    ? ""
    : data.items.length === 0
      ? "No missions match these filters."
      : missionResultsSummary(data);
  return <Page title="Missions" blurb="Search and filter the missions you own."
    actions={denied ? undefined : <Button variant="secondary" onClick={onRefresh}>Refresh</Button>}>
    {denied
      ? <div role="status" aria-live="polite" aria-atomic="true">
        <EmptyState title="Missions unavailable">
          This account does not have mission access.
        </EmptyState>
      </div>
      : <>
        <form className="missions-filters" aria-label="Filter missions" onSubmit={event => event.preventDefault()}>
          <TextField label="Search" name="q" value={list.q} maxLength={SEARCH_MAX_LENGTH}
            placeholder="Search by goal" autoComplete="off" spellCheck={false}
            onChange={value => onFilters({ q: value })} />
          <SelectField label="Status" name="status" value={list.status} options={MISSION_STATUS_OPTIONS}
            onChange={value => onFilters({ status: value as MissionStatus | "" })} />
          <SelectField label="Limit" name="limit" hint="Missions per page (1–100)"
            value={String(list.limit)}
            options={LIMIT_OPTIONS.map(limit => ({ value: String(limit), label: String(limit) }))}
            onChange={value => onFilters({ limit: Number(value) })} />
        </form>
        <StatusNote text={summary} />
        <DataState<MissionsPage> state={poll} now={now}
          emptyWhen={data => data.items.length === 0}
          empty={<EmptyResult title="No missions match these filters">
            No owned missions match the current search and status. Adjust the filters to see more.
          </EmptyResult>}>
          {data => <MissionResults data={data} list={list}
            onNext={onNext} onPrevious={onPrevious} onFirst={onFirst} />}
        </DataState>
      </>}
  </Page>;
}

export function MissionsPage({ request, errors }: { request: Request; errors: (error: unknown) => void }) {
  const access = useColonyAccess(request);
  const [list, setList] = useState<MissionListState>(initialMissionListState);
  const filters = missionFilters(list);
  const poll = useColonyPoll({ kind: "missions", filters }, { request, onError: errors });
  const denied = access.status === "ready" && access.access?.missions !== true;
  return <MissionsView
    poll={poll}
    list={list}
    denied={denied}
    onFilters={patch => setList(current => changeMissionFilters(current, patch))}
    onNext={cursor => setList(current => advanceMissionPage(current, cursor))}
    onPrevious={() => setList(current => previousMissionPage(current))}
    onFirst={() => setList(current => firstMissionPage(current))}
    onRefresh={poll.refresh}
  />;
}
