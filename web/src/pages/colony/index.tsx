// SOL-19's Colony page (SW-D04): observed operational pools and the running
// assignments this account owns, as a grid plus an equivalent accessible table.
//
// The page reads one snapshot from `GET /slots` through SW-D10's poller. The shared
// `/access` answer gates the whole view: while `colony` is false the poller is not
// mounted at all, so no `/colony/slots` request leaves a denied session. Pools are an
// administrator-only aggregate and never carry a mission or worker link; an empty pool
// list is "Capacity unavailable", never idle workers. Assignments are the signed-in
// person's own running slots, and both views render the same row model, fields, order
// and status text. A Details action appears only when the mounting page supplies it.

import type { ReactNode } from "react";

import type { Request } from "../../lib/api";
import type { Pool, Slot, Slots } from "../../lib/colony";
import { capitalised, date } from "../../lib/format";
import { useColonyAccess, useColonyPoll } from "../../lib/use-colony-poll";
import { Button, Card, DataTable, EmptyState, Page, type Column } from "../../ui";
import {
  CapacityState,
  DataState,
  EmptyResult,
  POOL_STATE_LABELS,
  PoolStateBadge,
  StatusNote,
  poolStateSummary,
  type ColonyDataStateInput,
} from "./data-state";

/** SOL-19 caps the pool aggregate at 32 entries and the slot list at 16. */
export const MAX_POOLS = 32;
export const MAX_ASSIGNMENTS = 16;

/** Every slot in `GET /slots` is an owned, running, unexpired assignment. */
export const SLOT_STATUS_TEXT = "Running";

/** The pool aggregate's own column list: opaque keys and counts, never a link. */
const POOL_COLUMNS: readonly Column<Pool>[] = [
  { key: "pool", header: "Pool", text: pool => pool.pool },
  {
    key: "state",
    header: "State",
    render: pool => <PoolStateBadge state={pool.state} />,
    text: pool => POOL_STATE_LABELS[pool.state],
  },
  { key: "used", header: "In use", align: "end", text: pool => pool.used },
  { key: "capacity", header: "Capacity", align: "end", text: pool => pool.capacity },
  { key: "foreground", header: "Foreground", align: "end", text: pool => pool.foreground },
  { key: "background", header: "Background", align: "end", text: pool => pool.background },
  { key: "queued", header: "Queued", align: "end", text: pool => pool.queued },
  { key: "quarantined", header: "Quarantined", align: "end", text: pool => pool.quarantined },
];

/** The one row model both the grid and the table render from. */
export type ColonyAssignmentRow = {
  /** Stable across polls: the server's mission and assignment pair. */
  key: string;
  slot: Slot;
  assignmentId: string;
  missionId: string;
  role: string;
  capability: string;
  startedAt: string;
  startedLabel: string;
  status: string;
  pool: string | null;
};

/** A stable identity for one slot, used as the list and table row key. */
export const slotKey = (slot: Pick<Slot, "mission_id" | "assignment_id">) =>
  `${slot.mission_id}:${slot.assignment_id}`;

/** The started instant as console date text; an unparseable value stays as it arrived. */
export function startedLabel(startedAt: string): string {
  const parsed = new Date(startedAt);
  return Number.isNaN(parsed.valueOf()) ? startedAt : date.format(parsed);
}

/** Roles read as words: `worker` is "Worker", `archivist` is "Archivist". */
export const roleLabel = (role: Slot["role"]) => capitalised(String(role));

/** Normalise the snapshot's assignments into the shared row model, capped at 16. */
export function assignmentRows(assignments: readonly Slot[]): ColonyAssignmentRow[] {
  return assignments.slice(0, MAX_ASSIGNMENTS).map(slot => ({
    key: slotKey(slot),
    slot,
    assignmentId: slot.assignment_id,
    missionId: slot.mission_id,
    role: roleLabel(slot.role),
    capability: slot.capability,
    startedAt: slot.started_at,
    startedLabel: startedLabel(slot.started_at),
    status: SLOT_STATUS_TEXT,
    pool: slot.pool,
  }));
}

/** The pool label and column are admin data: null means this session must not see them. */
export const showsPoolColumn = (pools: Pool[] | null): boolean => pools !== null;

/** One field shared by the card grid and the table: same header, order and text. */
export type ColonyAssignmentField = {
  key: "assignment" | "mission" | "role" | "capability" | "started" | "status" | "pool";
  header: string;
  text: (row: ColonyAssignmentRow) => string;
  render?: (row: ColonyAssignmentRow) => ReactNode;
};

const ASSIGNMENT_BASE_FIELDS: readonly ColonyAssignmentField[] = [
  { key: "assignment", header: "Assignment", text: row => row.assignmentId },
  { key: "mission", header: "Mission", text: row => row.missionId },
  { key: "role", header: "Role", text: row => row.role },
  { key: "capability", header: "Capability", text: row => row.capability },
  {
    key: "started",
    header: "Started",
    text: row => row.startedLabel,
    render: row => <time dateTime={row.startedAt}>{row.startedLabel}</time>,
  },
  { key: "status", header: "Status", text: row => row.status },
];

const ASSIGNMENT_POOL_FIELD: ColonyAssignmentField = {
  key: "pool",
  header: "Pool",
  text: row => row.pool ?? "—",
};

/** The fields both representations render; the pool field exists only for an admin view. */
export function assignmentFields(showPool: boolean): readonly ColonyAssignmentField[] {
  return showPool ? [...ASSIGNMENT_BASE_FIELDS, ASSIGNMENT_POOL_FIELD] : ASSIGNMENT_BASE_FIELDS;
}

/** A Details click handler only when the page supplied one; no handler means no action. */
export function slotDetailsHandler(
  onOpenSlot: ((slot: Slot) => void) | undefined,
  slot: Slot,
): (() => void) | undefined {
  return onOpenSlot ? () => onOpenSlot(slot) : undefined;
}

function FieldValue({ field, row }: { field: ColonyAssignmentField; row: ColonyAssignmentRow }) {
  return <>{field.render ? field.render(row) : field.text(row)}</>;
}

function AssignmentGrid({ rows, fields, onOpenSlot }: {
  rows: readonly ColonyAssignmentRow[];
  fields: readonly ColonyAssignmentField[];
  onOpenSlot?: (slot: Slot) => void;
}) {
  return <ul className="colony-assignment-grid" aria-label="Your running assignments as cards">
    {rows.map(row => {
      const open = slotDetailsHandler(onOpenSlot, row.slot);
      return <li key={row.key} className="colony-assignment-item" data-colony-slot={row.key}>
        <article className="colony-assignment-card"
          aria-label={`${row.role} assignment ${row.assignmentId}`}>
          <dl className="colony-assignment-fields">
            {fields.map(field => <div key={field.key} className="colony-assignment-field">
              <dt>{field.header}</dt>
              <dd><FieldValue field={field} row={row} /></dd>
            </div>)}
          </dl>
          {open && <div className="button-line">
            <Button variant="secondary" onClick={open}
              aria-label={`Details for ${row.role} assignment ${row.assignmentId}`}>Details</Button>
          </div>}
        </article>
      </li>;
    })}
  </ul>;
}

function AssignmentTable({ rows, fields, onOpenSlot }: {
  rows: readonly ColonyAssignmentRow[];
  fields: readonly ColonyAssignmentField[];
  onOpenSlot?: (slot: Slot) => void;
}) {
  return <div className="table-wrap colony-assignments-table-wrap">
    <table aria-label="Your running assignments table">
      <caption className="visually-hidden">Your running colony assignments</caption>
      <thead>
        <tr>
          {fields.map(field => <th key={field.key} scope="col">{field.header}</th>)}
          {onOpenSlot && <th scope="col" className="align-end"><span className="visually-hidden">Actions</span></th>}
        </tr>
      </thead>
      <tbody>
        {rows.map(row => {
          const open = slotDetailsHandler(onOpenSlot, row.slot);
          return <tr key={row.key} data-colony-slot={row.key}>
            {fields.map(field => <td key={field.key}><FieldValue field={field} row={row} /></td>)}
            {open && <td className="align-end row-actions">
              <Button variant="secondary" onClick={open}
                aria-label={`Details for ${row.role} assignment ${row.assignmentId}`}>Details</Button>
            </td>}
          </tr>;
        })}
      </tbody>
    </table>
  </div>;
}

function PoolTable({ pools }: { pools: readonly Pool[] }) {
  return <DataTable columns={POOL_COLUMNS} rows={pools.slice(0, MAX_POOLS)}
    rowKey={pool => pool.pool} className="colony-pool-table" />;
}

export type ColonySlotsSnapshotProps = {
  data: Slots;
  onOpenSlot?: (slot: Slot) => void;
};

/** One `GET /slots` snapshot: operational pools, then the owner's running assignments. */
export function ColonySlotsSnapshot({ data, onOpenSlot }: ColonySlotsSnapshotProps) {
  const rows = assignmentRows(data.assignments);
  const fields = assignmentFields(showsPoolColumn(data.pools));
  return <div className="colony-sections">
    <Card title="Operational capacity" appliesTo="Whole household"
      description="Observed pool aggregates from the colony runtime; no mission, endpoint, or model detail.">
      <div role="region" aria-label="Operational pool capacity">
        <CapacityState pools={data.pools}>
          <PoolTable pools={data.pools ?? []} />
        </CapacityState>
      </div>
    </Card>
    <Card title="Your running assignments" appliesTo="You"
      description="Assignments you own that are running now.">
      {rows.length === 0
        ? <EmptyResult title="No running assignments">
          This account has no running colony assignments right now.
        </EmptyResult>
        : <div className="colony-assignment-views">
          <section className="colony-assignment-view" aria-label="Assignment cards">
            <h3 className="colony-subhead">Grid</h3>
            <AssignmentGrid rows={rows} fields={fields} onOpenSlot={onOpenSlot} />
          </section>
          <section className="colony-assignment-view" aria-label="Assignment table">
            <h3 className="colony-subhead">Table</h3>
            <AssignmentTable rows={rows} fields={fields} onOpenSlot={onOpenSlot} />
          </section>
        </div>}
    </Card>
  </div>;
}

export function colonySlotsSummary(data: Slots): string {
  const count = Math.min(data.assignments.length, MAX_ASSIGNMENTS);
  const assignments = count === 0
    ? "No running assignments."
    : count === 1
      ? "1 running assignment."
      : `${count} running assignments.`;
  return data.pools === null ? assignments : `${assignments} ${poolStateSummary(data.pools)}`;
}

export type ColonySlotsState = ColonyDataStateInput & { data?: Slots | null };

export type ColonySlotsViewProps = {
  state: ColonySlotsState;
  onOpenSlot?: (slot: Slot) => void;
  /** Clock seam for tests; pages never pass it. */
  now?: number;
};

/** The page's snapshot state wrapper: loading, offline, error, stale and empty wording. */
export function ColonySlotsView({ state, onOpenSlot, now }: ColonySlotsViewProps) {
  const data = state.data ?? null;
  return <>
    <StatusNote text={data === null ? "" : colonySlotsSummary(data)} />
    <DataState state={state} now={now} className="colony-page-state">
      {snapshot => <ColonySlotsSnapshot data={snapshot} onOpenSlot={onOpenSlot} />}
    </DataState>
  </>;
}

function ColonySlotsLive({ request, errors, onOpenSlot }: {
  request: Request;
  errors: (error: unknown) => void;
  onOpenSlot?: (slot: Slot) => void;
}) {
  const poll = useColonyPoll({ kind: "slots" }, { request, onError: errors });
  return <ColonySlotsView state={poll} onOpenSlot={onOpenSlot} />;
}

function ColonyAccessPlaceholder({ status }: { status: string }) {
  const loading = status === "loading" || status === "idle";
  return <div role="status" aria-live="polite" aria-atomic="true" aria-busy={loading ? true : undefined}>
    {loading
      ? <EmptyState title="Loading colony access">
        Checking whether this session can read colony data.
      </EmptyState>
      : <EmptyState title="Colony unavailable">
        Colony data is not available for this session.
      </EmptyState>}
  </div>;
}

export type ColonyPageProps = {
  request: Request;
  errors: (error: unknown) => void;
  onOpenSlot?: (slot: Slot) => void;
};

/**
 * The Colony page. The shared access read decides whether the poller exists at all:
 * while `colony` is false, `ColonySlotsLive` is not mounted, so no `/colony/slots`
 * request is made for a denied session.
 */
export function ColonyPage({ request, errors, onOpenSlot }: ColonyPageProps) {
  const access = useColonyAccess(request);
  const granted = access.access?.colony === true;
  return <Page title="Colony" blurb="Observed colony capacity and the running assignments you own.">
    {granted
      ? <ColonySlotsLive request={request} errors={errors} onOpenSlot={onOpenSlot} />
      : <ColonyAccessPlaceholder status={access.status} />}
  </Page>;
}
