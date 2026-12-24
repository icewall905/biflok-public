// Bee Overview tab (UP-64): the role card (mascot, description, three skills, what it is doing
// now) and the automations it runs, plus switching it off or on.
import { useEffect, useState } from "react";

import type { PageProps } from "../../../lib/api";
import { listAutomations, problemOf, statusBadge, triggerWords, type ListedAutomation, conflictOf } from "../../../lib/automations";
import { updateBee } from "../../../lib/bees";
import { useHiveLive } from "../../../lib/hive";
import { relativeTime, roleName } from "../../../lib/hive-view";
import { Link, pathFor } from "../../../lib/router";
import { Badge, Button, Card, Mascot, moodFor, StatusMessage } from "../../../ui";
import { BeeNow } from "../stage";
import { BeeFrame, useBee } from "./shared";

export function BeeOverviewPage({ request, errors, id }: PageProps & { id: string }) {
  const { bee, missing, reload } = useBee(request, errors, id);
  const { data: live } = useHiveLive(request);
  const [automations, setAutomations] = useState<ListedAutomation[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<{ tone: "ok" | "error" | "warn"; text: string } | null>(null);
  const now = Date.now();

  useEffect(() => {
    void listAutomations(request, { bee: id }).then(result => setAutomations(result.automations ?? [])).catch(errors);
  }, [request, id]);

  async function toggle() {
    if (!bee) return;
    setBusy(true);
    setNotice(null);
    try {
      await updateBee(request, bee.id, bee.rev, { enabled: !bee.enabled });
      setNotice({ tone: "ok", text: bee.enabled ? `${bee.name} is off. Its automations won't run.` : `${bee.name} is back on.` });
    } catch (error) {
      setNotice(conflictOf(error) ? { tone: "warn", text: "Someone changed this bee just now. Reloaded; try again." }
        : { tone: "error", text: problemOf(error) });
    } finally {
      setBusy(false);
      await reload();
    }
  }

  const state = live?.bees.find(item => item.id === id);
  const mood = state ? moodFor(state.state, state.updated_at, now) : "happy";
  return <BeeFrame bee={bee} missing={missing} tab="overview" actions={bee && <>
    <Link to={pathFor("hive.bee.edit", { id })} className="secondary">Edit</Link>
    <Button busy={busy} onClick={() => void toggle()}>{bee.enabled ? "Switch off" : "Switch on"}</Button>
  </>}>
    {bee && <div className="automation-overview">
      <div aria-live="polite">{notice && <StatusMessage tone={notice.tone}>{notice.text}</StatusMessage>}</div>
      <Card className="bee-role-card">
        <div className="bee-role-head">
          <Mascot role={bee.mascot} accent={bee.accent} mood={mood} size={112} bee={bee} />
          <div>
            <p className="bee-role-name">{bee.name}</p>
            <p className="quiet">{roleName(bee.role)}{bee.colony_role ? ` · Colony ${bee.colony_role}` : ""}{bee.seeded_from ? " · Built in" : ""}</p>
            <p className="bee-role-state">
              {!bee.enabled ? <Badge>Off</Badge> : !state && <span className="quiet">No live state yet</span>}
            </p>
          </div>
        </div>
        {bee.enabled && state && <BeeNow bee={state} now={now} />}
        <p>{bee.description}</p>
        {bee.skills.length > 0 && <ul className="bee-skills" aria-label="Skills">
          {bee.skills.map(skill => <li key={skill}>{skill}</li>)}
        </ul>}
        <dl className="facts">
          <div><dt>Model</dt><dd>{bee.model_role}</dd></div>
          <div><dt>Tools</dt><dd>{bee.tool_grants.length ? bee.tool_grants.join(", ") : "None"}</dd></div>
          <div><dt>Revision</dt><dd>{bee.rev} · <Link to={pathFor("hive.bee.history", { id })}>History</Link></dd></div>
        </dl>
      </Card>
      <Card title="Automations it runs" actions={<Link to={`/hive/automations/new`}>New automation</Link>}>
        {automations === null ? <p className="quiet" role="status">Loading…</p>
          : automations.length === 0 ? <p className="quiet">None yet.</p>
            : <ul className="run-list" role="list">{automations.map(item => {
              const badge = statusBadge(item.status);
              return <li key={item.id}>
                <Link to={pathFor("hive.automation", { id: String(item.id) })} className="run-row">
                  <Badge tone={badge.tone}>{badge.label}</Badge>
                  <span className="run-summary">{item.title}</span>
                  <span className="quiet run-meta">{triggerWords(item.trigger)}</span>
                </Link>
              </li>;
            })}</ul>}
      </Card>
      <LifeCard request={request} id={id} now={now} />
    </div>}
  </BeeFrame>;
}

type Life = {
  mood?: string | null; interests?: string[]; story?: string; threads?: { text: string; since?: string | null }[];
  journal?: { kind: string; text: string; created_at: string; run_id?: number | null; importance?: number | null }[];
};

/** The agent's continuous history: its story, what is on its mind and its journal. Hidden until the server has it. */
function LifeCard({ request, id, now }: { request: PageProps["request"]; id: string; now: number }) {
  const [life, setLife] = useState<Life | null>(null);
  const [all, setAll] = useState(false);
  useEffect(() => {
    request<Life>(`/hive/bees/${encodeURIComponent(id)}/life`).then(setLife).catch(() => setLife(null));
  }, [request, id]);
  if (!life) return null;
  const journal = life.journal ?? [];
  const threads = life.threads ?? [];
  const shown = all ? journal : journal.slice(0, 12);
  return <Card title="Life" description="Everything it has done, decided and weighed, carried from run to run.">
    <dl className="facts">
      <div><dt>Mood</dt><dd>{life.mood || "Even"}</dd></div>
      <div><dt>Interests</dt><dd>{life.interests?.length ? life.interests.join(", ") : "None yet"}</dd></div>
    </dl>
    {life.story ? <><h4>Story so far</h4><p>{life.story}</p></> : null}
    {threads.length ? <><h4>On its mind</h4><ul>{threads.map((thread, index) => <li key={index}>
      {thread.text}{thread.since ? <>{" "}<time className="quiet fine" dateTime={thread.since}>{relativeTime(thread.since, now)}</time></> : null}
    </li>)}</ul></> : null}
    <h4>Journal</h4>
    {journal.length === 0 ? <p className="quiet">No journal notes yet.</p>
      : <ol className="pet-history">{shown.map((entry, index) => <li key={index}>
        <p><span className="board-role">{entry.kind}</span> {entry.text}{" "}
          <time className="quiet fine" dateTime={entry.created_at}>{relativeTime(entry.created_at, now)}</time></p>
      </li>)}</ol>}
    {journal.length > 12 ? <button type="button" className="link" onClick={() => setAll(!all)}>
      {all ? "Show fewer" : `Show all ${journal.length}`}</button> : null}
  </Card>;
}
