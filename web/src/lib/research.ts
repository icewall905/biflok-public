import { useRef } from "react";
import type { Request } from "./api";

export type QueuedResearch = { id: string; instruction: string; status: string };
export const researchPath = (id: string) => `/planner/research/${id}`;

/** Reuse the same submission ID when a request fails before its response reaches the browser. */
export function useResearchSubmission(request: Request) {
  const retry = useRef<{ question: string; id: string } | undefined>(undefined);

  return async (question: string): Promise<QueuedResearch> => {
    const text = question.trim();
    if (retry.current?.question !== text) retry.current = { question: text, id: crypto.randomUUID() };
    const submission = retry.current;
    const job = await request<QueuedResearch>("/me/research", { question: text, request_id: submission.id });
    if (retry.current === submission) retry.current = undefined;
    return job;
  };
}
