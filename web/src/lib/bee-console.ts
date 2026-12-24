// API client for the bee pages: a bee's tools for the signed-in person, one direct call, and the
// hook a panel uses to read one tool.
import { useCallback, useEffect, useRef, useState } from "react";

import type { Request } from "./api";
import { decisionProblem, type BeeConsole, type ToolDecision } from "./bee-console-view";

export * from "./bee-console-view";

const path = (id: string) => `/hive/bees/${encodeURIComponent(id)}`;

export const getBeeConsole = (request: Request, id: string) => request<BeeConsole>(`${path(id)}/console`);

export const callBeeTool = (request: Request, id: string, tool: string, args: Record<string, unknown> = {}) =>
  request<ToolDecision>(`${path(id)}/call`, { tool, arguments: args });

export type ToolRead = {
  data: Record<string, unknown> | null;
  problem: string | null;
  loading: boolean;
  reload: () => void;
};

/** Reads one tool for a panel; nothing is called when the bee may not use it. */
export function useToolRead(request: Request, bee: string, console: BeeConsole | null, tool: string,
  args: Record<string, unknown> = {}): ToolRead & { available: boolean } {
  const available = Boolean(console?.tools.some(item => item.id === tool));
  const key = JSON.stringify(args);
  const [state, setState] = useState<Omit<ToolRead, "reload">>({ data: null, problem: null, loading: available });
  const serial = useRef(0);
  const load = useCallback(() => {
    if (!available) return;
    const mine = ++serial.current;
    setState(current => ({ ...current, loading: true }));
    callBeeTool(request, bee, tool, JSON.parse(key) as Record<string, unknown>)
      .then(decision => {
        if (mine !== serial.current) return;
        setState({ data: decision.data ?? null, problem: decisionProblem(decision), loading: false });
      })
      .catch(error => {
        if (mine !== serial.current) return;
        setState({ data: null, problem: (error as Error).message, loading: false });
      });
  }, [request, bee, tool, key, available]);
  useEffect(load, [load]);
  return { ...state, available, reload: load };
}
