// SaveBar: Save stays disabled until something changes; the status line sits beside it.
import type { ReactNode } from "react";
import { date } from "../lib/format";
import { Button } from "./button";
import { StatusMessage } from "./status";

export function LastSaved({ at, by }: { at?: string | null; by?: string | null }) {
  if (!at) return null;
  const saved = new Date(at);
  return <span className="last-saved">
    Last saved <time dateTime={at}>{Number.isNaN(saved.valueOf()) ? at : date.format(saved)}</time>
    {by ? ` by ${by}` : ""}
  </span>;
}

export function SaveBar({ saving, dirty, onSave, onDiscard, status = "", error = "", at, by,
  saveLabel = "Save", children }: {
  saving: boolean;
  dirty: boolean;
  onSave: () => void;
  onDiscard: () => void;
  status?: string;
  error?: string;
  at?: string | null;
  by?: string | null;
  saveLabel?: string;
  children?: ReactNode;
}) {
  return <div className="save-bar">
    <div className="button-line">
      <Button variant="primary" busy={saving} disabled={!dirty} onClick={onSave}>{saving ? "Saving…" : saveLabel}</Button>
      <Button variant="secondary" disabled={!dirty || saving} onClick={onDiscard}>Discard</Button>
      {children}
    </div>
    <div className="save-bar-status">
      {error
        ? <StatusMessage tone="error">{error}</StatusMessage>
        : status ? <StatusMessage tone="ok">{status}</StatusMessage> : null}
      <LastSaved at={at} by={by} />
    </div>
  </div>;
}

export function TestResult({ result }: {
  result?: { ok: boolean; message: string; detail?: ReactNode };
}) {
  if (!result) return null;
  return result.ok
    ? <StatusMessage tone="ok">{result.message}{result.detail}</StatusMessage>
    : <StatusMessage tone="error">{result.message}</StatusMessage>;
}
