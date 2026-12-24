// The one save pattern: a draft, a dirty flag, a SaveBar and the leave guard.
import { useCallback, useEffect, useRef, useState } from "react";
import { APIError } from "../lib/api";
import { useLeaveGuard } from "../lib/router";

let globalErrorHandler: ((error: unknown) => void) | undefined;

/** Registered once by the shell so any 401 reaches the global handler. */
export function setErrorHandler(handler: ((error: unknown) => void) | undefined): void {
  globalErrorHandler = handler;
}

/** Hand a problem to the global handler, for a read that happens before a form exists. */
export function reportProblem(error: unknown): void {
  if (error instanceof APIError && error.status === 401) globalErrorHandler?.(error);
}

export type SettingsForm<T> = {
  draft: T;
  set: (patch: Partial<T> | ((current: T) => T)) => void;
  dirty: boolean;
  saving: boolean;
  status: string;
  error: string;
  save: () => Promise<boolean>;
  discard: () => void;
};

const staleMessage = "Someone else changed this while you were editing. Discard your edits to load the latest.";

export function useSettingsForm<T>({ load, save: persist, initial, errors = globalErrorHandler,
  leaveMessage }: {
  load: () => Promise<T>;
  save: (draft: T) => Promise<T | void>;
  initial: T;
  errors?: (error: unknown) => void;
  leaveMessage?: string;
}): SettingsForm<T> {
  const [draft, setDraft] = useState<T>(initial);
  const [baseline, setBaseline] = useState<T>(initial);
  const [saving, setSaving] = useState(false);
  const [status, setStatus] = useState("");
  const [error, setError] = useState("");

  const report = useCallback((problem: unknown) => {
    if (problem instanceof APIError && problem.status === 401) errors?.(problem);
    else if (problem instanceof APIError && problem.status === 409) setError(staleMessage);
    else setError((problem as Error).message);
  }, [errors]);

  const loader = useRef(load);
  loader.current = load;

  useEffect(() => {
    let active = true;
    void loader.current().then(value => {
      if (!active) return;
      setDraft(value);
      setBaseline(value);
    }).catch(problem => { if (active) report(problem); });
    return () => { active = false; };
  }, [report]);

  const dirty = JSON.stringify(draft) !== JSON.stringify(baseline);
  useLeaveGuard(dirty && !saving, leaveMessage);

  const set = useCallback((patch: Partial<T> | ((current: T) => T)) => {
    setDraft(current => typeof patch === "function" ? patch(current) : { ...current, ...patch });
    setStatus("");
    setError("");
  }, []);

  const save = useCallback(async () => {
    if (saving) return false;
    setSaving(true);
    setStatus("");
    setError("");
    try {
      const saved = await persist(draft);
      const next = (saved ?? draft) as T;
      setDraft(next);
      setBaseline(next);
      setStatus("Saved.");
      return true;
    } catch (problem) {
      report(problem);
      return false;
    } finally {
      setSaving(false);
    }
  }, [draft, persist, report, saving]);

  const discard = useCallback(() => {
    setDraft(baseline);
    setStatus("");
    setError("");
  }, [baseline]);

  return { draft, set, dirty, saving, status, error, save, discard };
}

export type Action<Result> = {
  run: () => Promise<Result | undefined>;
  busy: boolean;
  result?: Result;
  error: string;
  reset: () => void;
};

/** A one-shot button: run a request, keep its busy state and its result. */
export function useAction<Result>(action: () => Promise<Result>,
  { errors = globalErrorHandler }: { errors?: (error: unknown) => void } = {}): Action<Result> {
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<Result>();
  const [error, setError] = useState("");

  const current = useRef(action);
  current.current = action;

  const run = useCallback(async () => {
    setBusy(true);
    setError("");
    try {
      const next = await current.current();
      setResult(next);
      return next;
    } catch (problem) {
      if (problem instanceof APIError && problem.status === 401) errors?.(problem);
      else setError((problem as Error).message);
      return undefined;
    } finally {
      setBusy(false);
    }
  }, [errors]);

  const reset = useCallback(() => { setResult(undefined); setError(""); }, []);

  return { run, busy, result, error, reset };
}
