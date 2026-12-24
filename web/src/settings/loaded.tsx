// Read what a card edits before its form mounts, so no input ever shows a placeholder value
// and Save is never briefly enabled against an empty draft.
import { useEffect, useRef, useState } from "react";
import { Button, Card, StatusMessage, reportProblem } from "../ui";

export type Loaded<T> = { value?: T; problem: string; reload: () => void };

function problemText(error: unknown): string {
  return error instanceof Error ? error.message : "Biflok is unavailable.";
}

export function useLoaded<T>(load: () => Promise<T>): Loaded<T> {
  const [value, setValue] = useState<T>();
  const [problem, setProblem] = useState("");
  const [attempt, setAttempt] = useState(0);
  const loader = useRef(load);
  loader.current = load;
  useEffect(() => {
    let live = true;
    void loader.current().then(result => { if (live) setValue(result); }).catch(error => {
      reportProblem(error);
      if (live) setProblem(problemText(error));
    });
    return () => { live = false; };
  }, [attempt]);
  return { value, problem, reload: () => { setValue(undefined); setProblem(""); setAttempt(n => n + 1); } };
}

/** The card a section shows while its settings are on the way, or when the read failed. */
export function LoadPanel({ title, description, problem, onRetry }: {
  title: string;
  description: string;
  problem: string;
  onRetry: () => void;
}) {
  return <Card title={title} description={description} appliesTo="Whole household">
    {problem ? <>
      <StatusMessage tone="error">{problem}</StatusMessage>
      <div className="button-line"><Button onClick={onRetry}>Try again</Button></div>
    </> : <p className="helper" role="status">Loading…</p>}
  </Card>;
}
