// Agent builder panels (W2-03): tool pack picker, a live check of what the draft may do, and a
// test chat whose write tools never run. Shared by New and Edit.
import { useEffect, useState } from "react";

import { APIError, type Request } from "../../../lib/api";
import { problemOf } from "../../../lib/automations";
import { callLine, listPacks, previewDraft, tryAgent, type DraftPreview, type ToolPack, type TryResult } from "../../../lib/agent-builder";
import { Button, Card, StatusMessage } from "../../../ui";

/** A route this server doesn't have yet (older release) reads as a plain sentence, not "Method Not Allowed". */
function builderProblem(failure: unknown): string {
  if (failure instanceof APIError && (failure.status === 404 || failure.status === 405)) {
    return "This check isn't available on this server yet. It arrives with the next update.";
  }
  return problemOf(failure);
}

export function usePacks(request: Request, errors: (error: unknown) => void): ToolPack[] {
  const [packs, setPacks] = useState<ToolPack[]>([]);
  useEffect(() => {
    void listPacks(request).then(result => setPacks(result.packs ?? []))
      .catch(error => { if (!(error instanceof APIError && error.status === 404)) errors(error); });
  }, [request]);
  return packs;
}

export function PackField({ packs, value, onChange }: { packs: readonly ToolPack[]; value: string; onChange: (id: string) => void }) {
  const chosen = packs.find(pack => pack.id === value);
  return <label className="field wide"><span className="field-label">Tool pack</span>
    <select value={value} onChange={event => onChange(event.target.value)}>
      <option value="">No pack: only the tools ticked below</option>
      {packs.map(pack => <option key={pack.id} value={pack.id}>{pack.name}</option>)}
    </select>
    <span className="field-hint">{chosen
      ? `${chosen.description} Adds ${chosen.grants.length} tool${chosen.grants.length === 1 ? "" : "s"}; no pack can change your home.`
      : "A pack is a ready set of tools for one kind of job."}</span>
  </label>;
}

/** What the draft may actually do, checked by the server as you type (nothing is saved). */
export function DraftCheck({ request, draft }: { request: Request; draft: Record<string, unknown> | null }) {
  const [result, setResult] = useState<DraftPreview | null>(null);
  const [error, setError] = useState("");
  const key = JSON.stringify(draft);
  useEffect(() => {
    if (!draft) { setResult(null); return; }
    const controller = new AbortController();
    const timer = setTimeout(() => {
      previewDraft(request, draft, controller.signal)
        .then(next => { setResult(next); setError(""); })
        .catch(failure => { if (!controller.signal.aborted) setError(builderProblem(failure)); });
    }, 450);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [request, key]);
  return <Card className="builder-check">
    <h2>What it may do</h2>
    <div aria-live="polite">
      {error && <StatusMessage tone="error">{error}</StatusMessage>}
      {!result && !error && <p className="quiet fine">Fill in the form to see its tools.</p>}
      {result && <>
        {result.effective_grants.length
          ? <ul className="builder-grants">{result.effective_grants.map(grant => <li key={grant}><code>{grant}</code></li>)}</ul>
          : <p className="quiet fine">No tools. It can only talk.</p>}
        {result.rejected.length > 0 && <>
          <h3>Not allowed</h3>
          <ul className="builder-rejected">{result.rejected.map(item =>
            <li key={item.grant}><code>{item.grant}</code>: {item.reason}</li>)}</ul>
        </>}
        {result.warnings.map(warning => <StatusMessage key={warning} tone="warn">{warning}</StatusMessage>)}
      </>}
    </div>
  </Card>;
}

type Turn = { message: string; result?: TryResult; error?: string };

/** One-message test turns. Write tools are shown as "Would call", never run. */
export function TryPanel({ request, target }: {
  request: Request;
  target: { bee: string } | { draft: Record<string, unknown> } | null;
}) {
  const [message, setMessage] = useState("");
  const [turns, setTurns] = useState<Turn[]>([]);
  const [busy, setBusy] = useState(false);
  async function send() {
    const text = message.trim();
    if (!text || !target) return;
    setBusy(true);
    setMessage("");
    try {
      const result = await tryAgent(request, target, text);
      setTurns(list => [...list, { message: text, result }]);
    } catch (failure) {
      setTurns(list => [...list, { message: text, error: builderProblem(failure) }]);
    } finally {
      setBusy(false);
    }
  }
  return <Card className="builder-try">
    <h2>Try it</h2>
    <p className="quiet fine">Ask it something. Nothing it does here changes anything: write tools only show what they would do.</p>
    <ol className="builder-turns" aria-live="polite">
      {turns.map((turn, index) => <li key={index}>
        <p className="builder-you"><strong>You:</strong> {turn.message}</p>
        {turn.error && <StatusMessage tone="error">{turn.error}</StatusMessage>}
        {turn.result && <>
          {turn.result.calls.map((call, at) => <p key={at} className="builder-call"><code>{callLine(call)}</code></p>)}
          <p className="builder-reply">{turn.result.reply}</p>
        </>}
      </li>)}
    </ol>
    <form className="builder-ask" onSubmit={event => { event.preventDefault(); void send(); }}>
      <label className="visually-hidden" htmlFor="builder-message">Message</label>
      <input id="builder-message" value={message} maxLength={1000} disabled={!target}
        placeholder={target ? "What's on the shopping list?" : "Give it a name and a job first"}
        onChange={event => setMessage(event.target.value)} />
      <Button type="submit" busy={busy} disabled={!target || !message.trim()}>Send</Button>
    </form>
  </Card>;
}
