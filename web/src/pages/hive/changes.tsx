// Changes feed (UP-65): every definition revision, newest first and grouped by day. Filters for
// kind, agents only and one automation or bee; each row has a sentence, a diff toggle and Undo
// (back one revision, guarded by base_rev). The daily "what changed" digest links here.
import { useEffect, useMemo, useState } from "react";

import type { PageProps } from "../../lib/api";
import { changedFieldsSentence, conflictOf, listAutomations, problemOf, type ListedAutomation } from "../../lib/automations";
import { listAllBees, type Bee } from "../../lib/bees";
import { changeTarget, groupByDay } from "../../lib/changes-view";
import { undoChange } from "../../lib/hive";
import { changeSentence, relativeTime } from "../../lib/hive-view";
import { Link } from "../../lib/router";
import { Badge, Button, Card, Mascot, Page, StatusMessage } from "../../ui";
import { SideBySide } from "./automations/history";

type Change = {
  id: number; kind: string; ref: string; rev: number; op: string; author_kind: string; author_ref?: string | null;
  via?: string | null; reason?: string | null; created_at: string; title?: string | null; bee_id?: string | null;
  undoable: boolean; diff?: { changed_fields: string[]; text: string; previous_rev: number } | null;
};

const KINDS = [["", "Everything"], ["automation", "Automations"], ["bee", "Bees"], ["prompt", "Prompts"]] as const;

function query(params: Record<string, string | number | undefined>): string {
  const parts = Object.entries(params).filter(([, value]) => value !== undefined && value !== "")
    .map(([key, value]) => `${key}=${encodeURIComponent(String(value))}`);
  return parts.length ? `?${parts.join("&")}` : "";
}

export function ChangesPage({ request, errors }: PageProps) {
  const [kind, setKind] = useState("");
  const [agentsOnly, setAgentsOnly] = useState(false);
  const [target, setTarget] = useState("");          // "automation:4" or "bee:scout"
  const [items, setItems] = useState<Change[] | null>(null);
  const [more, setMore] = useState(false);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState<number | null>(null);
  const [notice, setNotice] = useState<{ tone: "ok" | "error" | "warn"; text: string } | null>(null);
  const [bees, setBees] = useState<Bee[]>([]);
  const [automations, setAutomations] = useState<ListedAutomation[]>([]);
  const now = Date.now();

  useEffect(() => {
    void listAllBees(request).then(result => setBees(result.bees ?? [])).catch(errors);
    void listAutomations(request).then(result => setAutomations(result.automations ?? [])).catch(errors);
  }, [request]);

  const [targetKind, targetRef] = target ? target.split(/:(.*)/s) : ["", ""];
  async function load(before?: number) {
    setLoading(true);
    try {
      const page = await request<{ changes: Change[]; more?: boolean }>(`/hive/changes${query({
        kind: targetKind || kind, ref: targetRef, author_kind: agentsOnly ? "bee" : undefined, limit: 50, before,
      })}`);
      setItems(current => before ? [...(current ?? []), ...page.changes] : page.changes);
      setMore(!!page.more);
    } catch (error) {
      errors(error);
    } finally {
      setLoading(false);
    }
  }
  useEffect(() => { void load(); }, [request, kind, agentsOnly, target]);

  const names = useMemo(() => new Map(bees.map(bee => [bee.id, bee.name])), [bees]);
  const byId = useMemo(() => new Map(bees.map(bee => [bee.id, bee])), [bees]);
  const groups = groupByDay(items ?? [], now);

  async function undo(item: Change) {
    setBusy(item.id);
    setNotice(null);
    try {
      await undoChange(request, item.kind as "automation" | "bee", item.ref, item.rev);
      setNotice({ tone: "ok", text: `Undone: ${item.title ?? item.ref} is back at revision ${item.rev - 1}.` });
    } catch (error) {
      setNotice(conflictOf(error) ? { tone: "warn", text: `${item.title ?? item.ref} changed again since this loaded. The feed is reloaded.` }
        : { tone: "error", text: problemOf(error) });
    } finally {
      setBusy(null);
      await load();
    }
  }

  return <Page title="Changes">
    <div className="automation-filters" role="group" aria-label="Filter changes">
      <label className="field inline"><span className="field-label">Kind</span>
        <select value={kind} disabled={!!target} onChange={event => setKind(event.target.value)}>
          {KINDS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select>
      </label>
      <label className="field inline grow"><span className="field-label">Automation or bee</span>
        <select value={target} onChange={event => setTarget(event.target.value)}>
          <option value="">All of them</option>
          <optgroup label="Automations">
            {automations.map(item => <option key={item.id} value={`automation:${item.id}`}>{item.title}</option>)}
          </optgroup>
          <optgroup label="Bees">
            {bees.map(bee => <option key={bee.id} value={`bee:${bee.id}`}>{bee.name}</option>)}
          </optgroup>
        </select>
      </label>
      <label className="toggle changes-agents">
        <input type="checkbox" role="switch" checked={agentsOnly} onChange={event => setAgentsOnly(event.target.checked)} />
        <span>Only changes by bees</span>
      </label>
    </div>
    <div aria-live="polite">{notice && <StatusMessage tone={notice.tone}>{notice.text}</StatusMessage>}</div>
    {items === null ? <p className="quiet" role="status">Loading…</p>
      : items.length === 0 ? <p className="quiet">No changes match.</p>
        : groups.map(group => <section key={group.key} className="changes-day" aria-labelledby={`day-${group.key}`}>
          <h2 id={`day-${group.key}`}>{group.label}</h2>
          <ol className="revision-list" role="list">{group.items.map(item => {
            const sentence = changeSentence({ ...item, type: "change", at: item.created_at }, names);
            const to = changeTarget(item.kind, item.ref);
            const bee = item.author_kind === "bee" ? byId.get(item.author_ref ?? "") : undefined;
            return <li key={item.id}><Card as="article" className="revision change-row">
              <header className="revision-head">
                {bee ? <Mascot role={bee.mascot} accent={bee.accent} size={28} bee={bee} />
                  : <span className="hive-avatar mini" aria-hidden="true">{sentence.who.charAt(0).toUpperCase()}</span>}
                <p className="change-sentence">
                  <strong>{sentence.who}</strong> {sentence.verb}{" "}
                  {to ? <Link to={to}>{sentence.what}</Link> : sentence.what}
                  <span className="quiet"> · rev {item.rev}</span>
                </p>
                <Badge>{item.kind}</Badge>
                {item.via && <Badge>{item.via}</Badge>}
                <time className="quiet" dateTime={item.created_at}>{relativeTime(item.created_at, now)}</time>
                {item.undoable && <Button className="revision-revert" busy={busy === item.id}
                  aria-label={`Undo: ${sentence.what}, back to revision ${item.rev - 1}`} onClick={() => void undo(item)}>Undo</Button>}
              </header>
              {item.reason && <p className="revision-reason">“{item.reason}”</p>}
              {item.diff && <details>
                <summary>{changedFieldsSentence(item.diff.changed_fields)} Show the diff</summary>
                <SideBySide text={item.diff.text} />
              </details>}
            </Card></li>;
          })}</ol>
        </section>)}
    {more && <Button busy={loading} onClick={() => void load(items?.at(-1)?.id)}>Older changes</Button>}
  </Page>;
}
