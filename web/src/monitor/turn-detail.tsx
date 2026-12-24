// Monitoring › one turn: its trace, its follow-up mark and the model's explanation.
import { useEffect, useState } from "react";
import { TurnLog } from "../lab/turn-log";
import { APIError, api } from "../lib/api";
import type { Trace } from "../lib/types";
import { Badge, Button, Card, Page, StatusMessage } from "../ui";
import { LabelButtons, NoiseGateCard } from "./noise-gate";

function save(name: string, value: unknown) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(value, null, 2) + "\n"], { type: "application/json" }));
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = name;
  anchor.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function TurnDetail({ id, errors }: { id: string; errors: (error: unknown) => void }) {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const [trace, setTrace] = useState<Trace>();

  useEffect(() => {
    let active = true;
    // The turn log reads the same record; this copy feeds the noise gate and the label.
    void api<Trace>(`/traces/${id}`).then(result => { if (active) setTrace(result); }).catch(error => {
      if (active && error instanceof APIError && error.status === 401) errors(error);
    });
    return () => { active = false; };
  }, [id]);

  async function download() {
    setBusy(true);
    setProblem("");
    try {
      save(`biflok-turn-${id}.json`, await api<Trace>(`/traces/${id}`));
    } catch (error) {
      if (error instanceof APIError && error.status === 401) errors(error);
      else setProblem((error as Error).message);
    } finally { setBusy(false); }
  }

  return <Page title={`Turn #${id}`} actions={
    <Button variant="secondary" busy={busy} onClick={() => void download()}>Download turn JSON</Button>
  }>
    {problem && <StatusMessage tone="error">{problem}</StatusMessage>}
    {trace?.voice && <>
      <NoiseGateCard trace={trace} />
      <Card title="Was this for Mycroft?" description="Your answer trains the noise gate's test cases."
        actions={trace.label ? <Badge tone="info">{trace.label === "addressed" ? "Was for Mycroft" : "Overheard"}</Badge>
          : undefined}>
        <LabelButtons trace={trace} errors={errors} onSaved={label => setTrace({ ...trace, label })} />
      </Card>
    </>}
    <TurnLog id={id} errors={errors} />
  </Page>;
}
