import { useEffect, useId, useRef } from "react";
import type { ReactNode } from "react";
import { APIError, type Request } from "../../lib/api";
import type { Assignment, MissionDetail, Slot } from "../../lib/colony";
import { capitalised, date } from "../../lib/format";
import { useColonyPoll } from "../../lib/use-colony-poll";
import { EmptyState } from "../../ui";
import { DataState, StatusNote, type ColonyDataStateInput } from "./data-state";
import { TurnLink } from "../memory/turn-link";

export const RESEARCH_OBSERVATION = "Research observation";

export const statusText = (status: string) => capitalised(status.replaceAll("_", " "));

export const missionGoalText = (goal: string | null | undefined) =>
  goal == null ? RESEARCH_OBSERVATION : goal;

export const timestampText = (value: string | null): string => {
  if (!value) return "—";
  const ms = Date.parse(value);
  return Number.isFinite(ms) ? date.format(new Date(ms)) : "—";
};

export const requiredText = (required: boolean) => required ? "Yes" : "No";

export function traceIdValue(value: unknown): number | null {
  return typeof value === "number" && Number.isInteger(value) && value > 0 ? value : null;
}

export function slotTraceId(
  slot: Pick<Slot, "trace_id">,
  detail?: Pick<MissionDetail, "trace_id"> | null,
): number | null {
  return traceIdValue(slot.trace_id) ?? traceIdValue(detail?.trace_id) ?? null;
}

export function findSlotAssignment(
  detail: Pick<MissionDetail, "assignments"> | null | undefined,
  assignmentId: string,
): Assignment | null {
  return detail?.assignments.find(item => item.id === assignmentId) ?? null;
}

export function slotDetailsSummary(
  detail: Pick<MissionDetail, "mission" | "assignments"> | null,
  slot: Pick<Slot, "assignment_id">,
): string {
  if (detail === null) return "";
  const assignment = findSlotAssignment(detail, slot.assignment_id);
  if (assignment === null) return "Assignment unavailable";
  return `Mission ${statusText(detail.mission.status)}. Assignment ${statusText(assignment.status)}.`;
}

export type SlotFailure = "missing" | "unauthorized" | "error" | null;

export function detailFailure(error: unknown): SlotFailure {
  if (error === null || error === undefined) return null;
  if (!(error instanceof APIError)) return "error";
  if (error.status === 404 || error.status === 403) return "missing";
  if (error.status === 401) return "unauthorized";
  return "error";
}

function Timestamp({ value }: { value: string | null }) {
  if (!value) return <>—</>;
  const ms = Date.parse(value);
  if (!Number.isFinite(ms)) return <>—</>;
  return <time dateTime={value}>{date.format(new Date(ms))}</time>;
}

export function SlotDetailsMissing() {
  return <EmptyState title="Assignment unavailable">
    This assignment was not found or is no longer available to this session.
  </EmptyState>;
}

export function SlotDetailsBody({ slot, detail }: { slot: Slot; detail: MissionDetail | null }) {
  if (!detail) return <SlotDetailsMissing />;
  const assignment = findSlotAssignment(detail, slot.assignment_id);
  if (assignment === null) return <SlotDetailsMissing />;
  const traceId = slotTraceId(slot, detail);
  return <div className="colony-slot-details-content">
    <section className="colony-slot-details-mission" aria-label="Mission">
      <h3 className="colony-slot-details-subtitle">Mission</h3>
      <p className="colony-slot-details-goal">{missionGoalText(detail.mission.goal)}</p>
      <dl className="colony-slot-details-summary">
        <div>
          <dt>Mission status</dt>
          <dd>{statusText(detail.mission.status)}</dd>
        </div>
      </dl>
    </section>
    <section className="colony-slot-details-assignment" aria-label="Assignment">
      <h3 className="colony-slot-details-subtitle">Assignment</h3>
      <dl className="colony-slot-details-fields">
        <div><dt>Role</dt><dd>{statusText(assignment.role)}</dd></div>
        <div><dt>Capability</dt><dd>{assignment.capability}</dd></div>
        <div><dt>Objective</dt><dd>{assignment.objective}</dd></div>
        <div><dt>Required</dt><dd>{requiredText(assignment.required)}</dd></div>
        <div><dt>Status</dt><dd>{statusText(assignment.status)}</dd></div>
        <div><dt>Ready at</dt><dd><Timestamp value={assignment.ready_at} /></dd></div>
        <div><dt>Updated at</dt><dd><Timestamp value={assignment.updated_at} /></dd></div>
        <div><dt>Finished at</dt><dd><Timestamp value={assignment.finished_at} /></dd></div>
      </dl>
    </section>
    {traceId !== null && <p className="colony-slot-details-trace">
      Related turn: <TurnLink turn={traceId} />
    </p>}
  </div>;
}

export function SlotDetailsDrawer({ onClose, children }: {
  onClose: () => void;
  children: ReactNode;
}) {
  const titleId = useId();
  const closeRef = useRef<HTMLButtonElement>(null);
  const closeSink = useRef(onClose);
  closeSink.current = onClose;

  useEffect(() => {
    const previous = typeof document === "undefined" ? null : document.activeElement;
    closeRef.current?.focus();
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !event.defaultPrevented) {
        event.preventDefault();
        closeSink.current();
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      if (previous instanceof HTMLElement && previous.isConnected) previous.focus();
    };
  }, []);

  return <aside className="colony-slot-details" role="dialog" aria-modal="false" aria-labelledby={titleId}>
    <header className="colony-slot-details-header">
      <h2 id={titleId} className="colony-slot-details-title">Assignment details</h2>
      <button type="button" className="secondary colony-slot-details-close" ref={closeRef}
        aria-label="Close assignment details" onClick={onClose}>Close</button>
    </header>
    <div className="colony-slot-details-body">{children}</div>
  </aside>;
}

export type SlotDetailsPollState = ColonyDataStateInput & {
  data?: MissionDetail | null;
  stopped?: boolean;
};

export function SlotDetailsView({ slot, state, onClose }: {
  slot: Slot;
  state: SlotDetailsPollState;
  onClose: () => void;
}) {
  const detail = state.data ?? null;
  const failure = detailFailure(state.error);
  const denied = state.stopped === true && detail === null && state.error == null;
  const unavailable = detail === null && (
    failure === "missing" || failure === "unauthorized" || denied
  );
  const assignment = detail === null ? null : findSlotAssignment(detail, slot.assignment_id);
  const missing = unavailable || (detail !== null && assignment === null);
  const status = missing ? "Assignment unavailable" : slotDetailsSummary(detail, slot);
  const body = missing
    ? <SlotDetailsBody slot={slot} detail={null} />
    : <DataState state={state}>
      {data => <SlotDetailsBody slot={slot} detail={data} />}
    </DataState>;
  return <SlotDetailsDrawer onClose={onClose}>
    <StatusNote text={status} />
    {body}
  </SlotDetailsDrawer>;
}

export type SlotDetailsProps = {
  request: Request;
  errors: (error: unknown) => void;
  slot: Slot;
  onClose: () => void;
};

export function SlotDetails({ request, errors, slot, onClose }: SlotDetailsProps) {
  const poll = useColonyPoll(
    { kind: "mission", id: slot.mission_id },
    { request, onError: errors },
  );
  return <SlotDetailsView slot={slot} state={poll} onClose={onClose} />;
}
