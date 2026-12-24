import { useEffect, useState } from "react";
import { APIError, api } from "../lib/api";
import { date, outcome, stageLabel, time, traceSource, turnDate } from "../lib/format";
import { Link } from "../lib/router";
import type { Explanation, Followup, Trace } from "../lib/types";
import { Waterfall } from "./waterfall";

export function TurnLog({ id, errors, liveTrace }: {
  id: string; errors: (error: unknown) => void; liveTrace?: Trace;
}) {
  const [trace, setTrace] = useState<Trace>();
  const [problem, setProblem] = useState("");
  const [copyStatus, setCopyStatus] = useState("");
  const [followup, setFollowup] = useState<Followup | null>(null);
  const [comment, setComment] = useState("");
  const [followupNote, setFollowupNote] = useState("");
  const [followupProblem, setFollowupProblem] = useState("");
  const [saving, setSaving] = useState(false);
  const [explanation, setExplanation] = useState("");
  const [explainModel, setExplainModel] = useState("");
  const [explaining, setExplaining] = useState(false);
  const [explainProblem, setExplainProblem] = useState("");
  useEffect(() => {
    let active = true;
    void api<Trace>(`/traces/${id}`).then(result => {
      if (!active) return;
      setTrace(result);
      setFollowup(result.followup ?? null);
      setComment(result.followup?.comment ?? "");
    }).catch(error => {
      if (!active) return;
      if (error instanceof APIError && error.status === 401) errors(error);
      else setProblem((error as Error).message);
    });
    return () => { active = false; };
  }, [id]);

  async function copy(value: string, label: string) {
    try {
      await navigator.clipboard.writeText(value);
      setCopyStatus(`${label} copied.`);
    } catch {
      setCopyStatus("Clipboard unavailable. You can select the ID or copy the browser address.");
    }
  }

  async function saveFollowup() {
    setSaving(true);
    setFollowupProblem("");
    setFollowupNote("");
    try {
      const note = await api<Followup>(`/traces/${id}/followup`, { comment: comment.trim() || null }, "PUT");
      setFollowup(note);
      setComment(note.comment ?? "");
      setFollowupNote(note.comment ? "Comment saved." : "Marked for follow-up.");
    } catch (error) {
      if (error instanceof APIError && error.status === 401) errors(error);
      else setFollowupProblem((error as Error).message);
    } finally { setSaving(false); }
  }

  async function explainTurn() {
    setExplaining(true);
    setExplainProblem("");
    try {
      const result = await api<Explanation>(`/traces/${id}/explain`, {}, "POST");
      setExplanation(result.explanation);
      setExplainModel(result.model);
    } catch (error) {
      if (error instanceof APIError && error.status === 401) errors(error);
      else setExplainProblem((error as Error).message);
    } finally { setExplaining(false); }
  }

  async function removeFollowup() {
    setSaving(true);
    setFollowupProblem("");
    setFollowupNote("");
    try {
      await api(`/traces/${id}/followup`, undefined, "DELETE");
      setFollowup(null);
      setComment("");
      setFollowupNote("Mark removed.");
    } catch (error) {
      if (error instanceof APIError && error.status === 401) errors(error);
      else setFollowupProblem((error as Error).message);
    } finally { setSaving(false); }
  }

  return <section className="turn-log">
    <Link to="/monitor/turns">← Back to turns</Link>
    {problem ? <p className="error" role="alert">{problem}</p> : trace ? <>
      <section className="turns">
        <header className="panel-title">
          <div><h2>Turn #{trace.id}</h2><time dateTime={trace.created_at}>{turnDate.format(new Date(trace.created_at))}</time></div>
          <div className="button-line">
            <button className="secondary" onClick={() => void copy(`#${trace.id}`, "Turn ID")}>Copy ID</button>
            <button className="secondary" onClick={() => void copy(location.href, "Link")}>Copy link</button>
          </div>
        </header>
        <p role="status">{copyStatus}</p>
        <dl className="turn-overview">
          <div><dt>Source</dt><dd>{traceSource(trace.source)}</dd></div>
          <div><dt>Outcome</dt><dd>{outcome(trace.outcome)}</dd></div>
          <div><dt>Duration</dt><dd>{time(trace.duration_ms)}</dd></div>
          <div><dt>Revision</dt><dd>{trace.revision}</dd></div>
        </dl>
        <details className="turn-metadata">
          <summary>Turn details</summary>
          <p>Turn UUID <code>{trace.turn_id}</code></p>
          <p>Recorded at <code>{trace.created_at}</code></p>
          <p>Source <code>{trace.source}</code> · Outcome <code>{trace.outcome}</code></p>
        </details>
      </section>
      <section className="turns turn-followup">
        <header className="panel-title">
          <div>
            <h2>Follow-up</h2>
            <p>{followup
              ? `Marked by ${followup.created_by} on ${date.format(new Date(followup.created_at))}.`
              : "Mark this turn so it can be found and investigated later."}</p>
          </div>
          {followup && <span className="followup-badge">Marked</span>}
        </header>
        <label>Comment (optional)
          <textarea rows={2} maxLength={1000} value={comment} placeholder="What looks wrong with this turn?"
            onChange={event => { setComment(event.target.value); setFollowupNote(""); }} />
        </label>
        <div className="button-line">
          <button type="button" className="action" disabled={saving} onClick={() => void saveFollowup()}>
            {saving ? "Saving…" : followup ? "Save comment" : "Mark for follow-up"}
          </button>
          {followup && <button type="button" className="secondary" disabled={saving}
            onClick={() => void removeFollowup()}>Remove mark</button>}
        </div>
        {followupNote && <p role="status">{followupNote}</p>}
        {followupProblem && <p className="error" role="alert">{followupProblem}</p>}
      </section>
      <section className="turns turn-explain">
        <header className="panel-title">
          <div>
            <h2>What happened?</h2>
            <p>Ask the configured model to explain this turn in plain language and flag anything that may not have worked.</p>
          </div>
          <button type="button" className="action" disabled={explaining} onClick={() => void explainTurn()}>
            {explaining ? "Reading the log…" : explanation ? "Ask again" : "Explain this turn"}
          </button>
        </header>
        {explanation
          ? <div className="explain-answer" aria-live="polite">
            <p>{explanation}</p>
            <p className="explain-model">Explained by {explainModel}</p>
          </div>
          : <p className="helper">Sends this turn's saved log to the configured model.</p>}
        {explainProblem && <p className="error" role="alert">{explainProblem}</p>}
      </section>
      <Waterfall trace={{ ...trace, messages: trace.messages ?? liveTrace?.messages }} />
      {trace.messages?.context && <section className="turns turn-diagnostics">
        <h2>Call details</h2>
        <details><summary>Request context</summary><pre>{JSON.stringify(trace.messages.context, null, 2)}</pre></details>
        <details><summary>Configured models</summary><pre>{JSON.stringify(trace.messages.models, null, 2)}</pre></details>
        {trace.messages.diagnostics?.map(({ stage, ...detail }, index) =>
          <details key={index}><summary>{stageLabel(stage)}</summary><pre>{JSON.stringify(detail, null, 2)}</pre></details>)}
      </section>}
    </> : <p role="status">Loading turn #{id}…</p>}
  </section>;
}
