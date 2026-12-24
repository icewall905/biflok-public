import { useEffect, useId, useRef, useState } from "react";
import type { KeyboardEvent as ReactKeyboardEvent, RefObject } from "react";
import type { Request } from "../../lib/api";
import { cancelMission, describeColonyFailure, type MissionDetail, type MissionSummary } from "../../lib/colony";
import { Button } from "../../ui/button";
import { StatusMessage, type StatusTone } from "../../ui/status";

export const CANCEL_TRIGGER_LABEL = "Cancel mission";
export const CANCEL_DIALOG_TITLE = "Cancel this mission?";
export const CANCEL_DIALOG_BODY =
  "Cancellation stops new work and fences attempts. It does not undo or retry any external action, and it does not roll back work already done.";
export const CANCEL_CONFIRM_LABEL = "Confirm cancellation";
export const CANCEL_BUSY_LABEL = "Requesting cancellation…";
export const CANCEL_BACK_LABEL = "Back";
export const CANCEL_REQUESTED_MESSAGE =
  "Cancellation requested… New work stops and attempts are fenced; external actions are not undone or retried.";
export const CANCEL_CONFLICT_MESSAGE =
  "The mission changed before the cancellation was recorded. The latest snapshot has been reloaded.";
export const CANCEL_FAILED_MESSAGE =
  "Cancellation could not be requested. Refresh the mission before trying again.";

export type MissionControlCapabilities = { cancel: boolean; retry: false };

export function missionControlCapabilities(
  detail: Pick<MissionDetail, "can_cancel" | "can_retry">,
): MissionControlCapabilities {
  return { cancel: detail.can_cancel === true, retry: false };
}

export type CancelConfirmationCopy = {
  title: string;
  body: string;
  confirmLabel: string;
  busyLabel: string;
  backLabel: string;
};

export function cancelConfirmationCopy(): CancelConfirmationCopy {
  return {
    title: CANCEL_DIALOG_TITLE,
    body: CANCEL_DIALOG_BODY,
    confirmLabel: CANCEL_CONFIRM_LABEL,
    busyLabel: CANCEL_BUSY_LABEL,
    backLabel: CANCEL_BACK_LABEL,
  };
}

export type CancelStatus = { tone: StatusTone; text: string };

export type CancelOutcome =
  | { kind: "requested"; summary: MissionSummary }
  | { kind: "conflict"; error: unknown }
  | { kind: "failed"; error: unknown };

export function cancelOutcomeStatus(kind: CancelOutcome["kind"]): CancelStatus {
  if (kind === "requested") return { tone: "ok", text: CANCEL_REQUESTED_MESSAGE };
  if (kind === "conflict") return { tone: "info", text: CANCEL_CONFLICT_MESSAGE };
  return { tone: "error", text: CANCEL_FAILED_MESSAGE };
}

export const isCancelConflict = (error: unknown) => describeColonyFailure(error) === "conflict";

export type SubmitCancelOptions = {
  request: Request;
  missionId: string;
  onRefresh: () => void;
  errors: (error: unknown) => void;
  isActive?: () => boolean;
};

export async function submitCancel({
  request,
  missionId,
  onRefresh,
  errors,
  isActive = () => true,
}: SubmitCancelOptions): Promise<CancelOutcome | null> {
  let summary: MissionSummary;
  try {
    summary = await cancelMission(request, missionId);
  } catch (error) {
    if (!isActive()) return null;
    if (isCancelConflict(error)) {
      onRefresh();
      return { kind: "conflict", error };
    }
    errors(error);
    return { kind: "failed", error };
  }
  if (!isActive()) return null;
  onRefresh();
  return { kind: "requested", summary };
}

const DIALOG_FOCUSABLE =
  "button:not([disabled]), a[href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex=\"-1\"])";

function dialogFocusables(dialog: HTMLElement): HTMLElement[] {
  return [...dialog.querySelectorAll<HTMLElement>(DIALOG_FOCUSABLE)];
}

export type CancelDialogProps = {
  busy?: boolean;
  onConfirm: () => void;
  onBack: () => void;
  onBackdrop?: () => void;
  onKeyDown?: (event: ReactKeyboardEvent<HTMLDivElement>) => void;
  dialogRef?: RefObject<HTMLDivElement | null>;
  titleId?: string;
  bodyId?: string;
};

export function CancelDialog({
  busy = false,
  onConfirm,
  onBack,
  onBackdrop,
  onKeyDown,
  dialogRef,
  titleId = "mission-cancel-title",
  bodyId = "mission-cancel-body",
}: CancelDialogProps) {
  const copy = cancelConfirmationCopy();
  return <div className="mission-controls-scrim"
    onMouseDown={event => { if (event.target === event.currentTarget) onBackdrop?.(); }}>
    <div className="mission-controls-dialog" role="dialog" aria-modal="true"
      aria-labelledby={titleId} aria-describedby={bodyId}
      aria-busy={busy || undefined}
      ref={dialogRef} tabIndex={-1} onKeyDown={onKeyDown}>
      <span className="visually-hidden mission-controls-busy" role="status" aria-live="polite" aria-atomic="true">
        {busy ? copy.busyLabel : ""}
      </span>
      <h2 id={titleId} className="mission-controls-title">{copy.title}</h2>
      <p id={bodyId} className="mission-controls-body">{copy.body}</p>
      <div className="button-line mission-controls-dialog-actions">
        <Button variant="danger" busy={busy} onClick={onConfirm}>
          {busy ? copy.busyLabel : copy.confirmLabel}
        </Button>
        <Button variant="secondary" disabled={busy} onClick={onBack}>{copy.backLabel}</Button>
      </div>
    </div>
  </div>;
}

export type MissionControlsProps = {
  request: Request;
  errors: (error: unknown) => void;
  detail: MissionDetail;
  onRefresh: () => void;
};

export function MissionControls({ request, errors, detail, onRefresh }: MissionControlsProps) {
  const capabilities = missionControlCapabilities(detail);
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState<CancelStatus | null>(null);
  const rootRef = useRef<HTMLDivElement>(null);
  const dialogRef = useRef<HTMLDivElement>(null);
  const restoreFocus = useRef(false);
  const mounted = useRef(true);
  const id = useId();
  const titleId = `${id}-title`;
  const bodyId = `${id}-body`;
  const missionId = detail.mission.id;
  const missionIdRef = useRef(missionId);
  missionIdRef.current = missionId;

  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  useEffect(() => {
    if (confirming) {
      restoreFocus.current = true;
      dialogRef.current?.focus();
    } else if (restoreFocus.current) {
      restoreFocus.current = false;
      const root = rootRef.current;
      const trigger = root?.querySelector<HTMLButtonElement>(".mission-controls-cancel");
      if (trigger && !trigger.disabled) trigger.focus();
      else root?.focus();
    }
  }, [confirming]);

  useEffect(() => {
    if (confirming && busy) dialogRef.current?.focus();
  }, [busy, confirming]);

  useEffect(() => {
    if (!confirming) return;
    const onDocumentKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented) return;
      const dialog = dialogRef.current;
      if (!dialog || dialog.contains(document.activeElement)) return;
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        if (!busy) setConfirming(false);
        return;
      }
      if (event.key === "Tab") {
        event.preventDefault();
        const focusable = dialogFocusables(dialog);
        if (focusable.length === 0) dialog.focus();
        else (event.shiftKey ? focusable[focusable.length - 1] : focusable[0]).focus();
      }
    };
    document.addEventListener("keydown", onDocumentKeyDown);
    return () => document.removeEventListener("keydown", onDocumentKeyDown);
  }, [busy, confirming]);

  useEffect(() => {
    if (confirming && !capabilities.cancel) setConfirming(false);
  }, [confirming, capabilities.cancel]);

  const hadCancel = useRef(capabilities.cancel);

  useEffect(() => {
    if (capabilities.cancel) {
      hadCancel.current = true;
      return;
    }
    if (!hadCancel.current) return;
    hadCancel.current = false;
    const root = rootRef.current;
    if (!root) return;
    const active = document.activeElement;
    if (active === root) return;
    if (active === null || active === document.body || root.contains(active)) {
      root.focus({ preventScroll: true });
    }
  }, [capabilities.cancel]);

  function openConfirmation() {
    setStatus(null);
    setConfirming(true);
  }

  function closeConfirmation() {
    if (busy) return;
    setConfirming(false);
  }

  function handleDialogKeyDown(event: ReactKeyboardEvent<HTMLDivElement>) {
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      if (!busy) setConfirming(false);
      return;
    }
    if (event.key !== "Tab") return;
    const dialog = dialogRef.current;
    if (!dialog) return;
    const focusable = dialogFocusables(dialog);
    if (focusable.length === 0) {
      event.preventDefault();
      dialog.focus();
      return;
    }
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    const active = document.activeElement;
    if (event.shiftKey) {
      if (active === first || active === dialog) {
        event.preventDefault();
        last.focus();
      }
    } else if (active === last || active === dialog) {
      event.preventDefault();
      first.focus();
    }
  }

  async function confirmCancel() {
    if (busy || !capabilities.cancel) return;
    const targetId = detail.mission.id;
    setBusy(true);
    const outcome = await submitCancel({
      request,
      missionId: targetId,
      onRefresh,
      errors,
      isActive: () => mounted.current && missionIdRef.current === targetId,
    });
    if (!mounted.current || missionIdRef.current !== targetId) return;
    setBusy(false);
    setConfirming(false);
    if (outcome === null) return;
    setStatus(cancelOutcomeStatus(outcome.kind));
  }

  return <div className="mission-controls" ref={rootRef} tabIndex={-1} role="group"
    aria-label="Mission actions" data-mission-id={missionId}>
    {capabilities.cancel && <div className="button-line mission-controls-actions">
      <Button variant="danger" className="mission-controls-cancel"
        aria-haspopup="dialog" aria-expanded={confirming}
        onClick={openConfirmation}>{CANCEL_TRIGGER_LABEL}</Button>
    </div>}
    <StatusMessage tone={status?.tone ?? "info"} className="mission-controls-status">
      {status?.text ?? ""}
    </StatusMessage>
    {confirming && capabilities.cancel && <CancelDialog
      busy={busy}
      onConfirm={() => void confirmCancel()}
      onBack={closeConfirmation}
      onBackdrop={closeConfirmation}
      onKeyDown={handleDialogKeyDown}
      dialogRef={dialogRef}
      titleId={titleId}
      bodyId={bodyId}
    />}
  </div>;
}
