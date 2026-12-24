// Automations list (UP-63): a table or cards, filters for owner, bee, status and kind, and bulk
// pause/resume through the same per-automation actions the detail page uses.
import { useEffect, useMemo, useState } from "react";

import type { PageProps } from "../../../lib/api";
import {
  listAutomations, pause, problemOf, resume, sortAutomations, statusBadge, triggerWords, type ListedAutomation,
} from "../../../lib/automations";
import { clockTime, relativeTime, runOutcome } from "../../../lib/hive-view";
import { hashParam, Link, pathFor } from "../../../lib/router";
import { Badge, Button, Card, MascotEmptyState, Page, roleMascot, StatusMessage } from "../../../ui";
import { BeeChip, useBees } from "./shared";

const STATUSES = [["", "Any status"], ["active", "Active"], ["needs_you", "Needs you"], ["paused", "Paused"],
  ["failed", "Failed"], ["done", "Finished"]] as const;
const KINDS = [["", "Any kind"], ["watch", "Watch"], ["digest", "Digest"], ["routine", "Routine"],
  ["research", "Research"], ["custom", "Custom"]] as const;
const VIEW_KEY = "biflok.automations.view";

export function AutomationsPage({ request, errors }: PageProps) {
  const bees = useBees(request, errors);
  const [items, setItems] = useState<ListedAutomation[] | null>(null);
  const [me, setMe] = useState<string | null>(null);
  const [scope, setScope] = useState<"all" | "mine">("all");
  const [bee, setBee] = useState("");
  const [status, setStatus] = useState("");
  // `#/hive/automations?kind=watch` (where the old Watches page sends admins) opens pre-filtered.
  const [kind, setKind] = useState(() => {
    const wanted = hashParam("kind") ?? "";
    return KINDS.some(([value]) => value === wanted) ? wanted : "";
  });
  const [search, setSearch] = useState("");
  const [view, setView] = useState<"table" | "cards">(() => {
    const saved = localStorage.getItem(VIEW_KEY);
    if (saved === "cards" || saved === "table") return saved;
    return window.matchMedia("(max-width: 700px)").matches ? "cards" : "table";
  });
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<{ tone: "ok" | "error"; text: string } | null>(null);
  const now = Date.now();

  const load = () => listAutomations(request, { bee, status, owner: scope === "mine" ? me ?? undefined : undefined })
    .then(result => setItems(result.automations ?? [])).catch(errors);
  useEffect(() => { void request<{ person_key: string | null }>("/me").then(value => setMe(value.person_key)).catch(() => {}); }, [request]);
  useEffect(() => { void load(); }, [request, bee, status, scope, me]);
  const chooseView = (value: "table" | "cards") => { setView(value); localStorage.setItem(VIEW_KEY, value); };

  const shown = useMemo(() => {
    const words = search.trim().toLowerCase();
    return sortAutomations((items ?? []).filter(item => (!kind || item.kind === kind)
      && (!words || `${item.title} ${item.instruction}`.toLowerCase().includes(words))));
  }, [items, kind, search]);
  const visibleSelected = shown.filter(item => selected.has(item.id));

  const toggle = (id: number) => setSelected(current => {
    const next = new Set(current);
    if (next.has(id)) next.delete(id); else next.add(id);
    return next;
  });

  async function bulk(action: "pause" | "resume") {
    setBusy(true);
    setNotice(null);
    const targets = visibleSelected.filter(item => action === "pause" ? item.status === "active" || item.status === "needs_you" : item.status === "paused");
    const failed: string[] = [];
    for (const item of targets) {
      try {
        await (action === "pause" ? pause : resume)(request, item.id);
      } catch (error) {
        failed.push(`${item.title}: ${problemOf(error)}`);
      }
    }
    setBusy(false);
    setSelected(new Set());
    const done = targets.length - failed.length;
    setNotice(failed.length
      ? { tone: "error", text: `${done} ${action === "pause" ? "paused" : "resumed"}. Not changed: ${failed.join("; ")}` }
      : { tone: "ok", text: `${done} automation${done === 1 ? "" : "s"} ${action === "pause" ? "paused" : "resumed"}.` });
    await load();
  }

  const filters = <div className="automation-filters" role="group" aria-label="Filter automations">
    <div className="segmented" role="radiogroup" aria-label="Whose">
      {(["all", "mine"] as const).map(value => <button key={value} type="button" role="radio" aria-checked={scope === value}
        className={scope === value ? "active" : ""} disabled={value === "mine" && !me}
        onClick={() => setScope(value)}>{value === "all" ? "Household" : "Mine"}</button>)}
    </div>
    <label className="field inline"><span className="field-label">Bee</span>
      <select value={bee} onChange={event => setBee(event.target.value)}>
        <option value="">Any bee</option>
        {bees.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
      </select>
    </label>
    <label className="field inline"><span className="field-label">Status</span>
      <select value={status} onChange={event => setStatus(event.target.value)}>
        {STATUSES.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
      </select>
    </label>
    <label className="field inline"><span className="field-label">Kind</span>
      <select value={kind} onChange={event => setKind(event.target.value)}>
        {KINDS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
      </select>
    </label>
    <label className="field inline grow"><span className="field-label">Search</span>
      <input type="search" value={search} placeholder="Title or instruction" onChange={event => setSearch(event.target.value)} />
    </label>
    <div className="segmented" role="radiogroup" aria-label="View">
      {(["table", "cards"] as const).map(value => <button key={value} type="button" role="radio" aria-checked={view === value}
        className={view === value ? "active" : ""} onClick={() => chooseView(value)}>{value === "table" ? "Table" : "Cards"}</button>)}
    </div>
  </div>;

  const lastRun = (item: ListedAutomation) => {
    if (!item.last_run_at) return <span className="quiet">Never</span>;
    const outcome = runOutcome(item.last_outcome ?? (item.consecutive_failures ? "failed" : "success"));
    return <span className="last-run"><span className={`outcome-dot ${outcome.tone}`} aria-hidden="true" />
      <span>{relativeTime(item.last_run_at, now)}<span className="visually-hidden">, {outcome.label}</span></span></span>;
  };

  return <Page title="Automations"
    actions={<Link to="/hive/automations/new" className="action">New automation</Link>}>
    {filters}
    {visibleSelected.length > 0 && <div className="bulk-bar" role="region" aria-label="Selected automations">
      <span>{visibleSelected.length} selected</span>
      <Button busy={busy} onClick={() => void bulk("pause")}>Pause</Button>
      <Button busy={busy} onClick={() => void bulk("resume")}>Resume</Button>
      <Button variant="link" disabled={busy} onClick={() => setSelected(new Set())}>Clear</Button>
    </div>}
    <div aria-live="polite">{notice && <StatusMessage tone={notice.tone}>{notice.text}</StatusMessage>}</div>
    {items === null ? <p className="quiet" role="status">Loading…</p>
      : shown.length === 0 ? <MascotEmptyState mascotSrc={roleMascot("planner") ?? ""} alt="" label="No automations here"
        description={items.length ? "Nothing matches these filters." : "Start one from a blueprint, or describe it to Biflok."}
        action={<Link to="/hive/automations/new" className="action">New automation</Link>} />
        : view === "table"
          ? <div className="table-wrap"><table className="automations-table">
            <thead><tr>
              <th scope="col"><input type="checkbox" aria-label="Select all shown"
                checked={visibleSelected.length === shown.length}
                onChange={event => setSelected(event.target.checked ? new Set(shown.map(item => item.id)) : new Set())} /></th>
              <th scope="col">Title</th><th scope="col">Bee</th><th scope="col">When</th><th scope="col">Status</th>
              <th scope="col">Last run</th><th scope="col">Next run</th><th scope="col">Owner</th>
            </tr></thead>
            <tbody>{shown.map(item => {
              const badge = statusBadge(item.status);
              return <tr key={item.id} className={selected.has(item.id) ? "selected" : undefined}>
                <td><input type="checkbox" aria-label={`Select ${item.title}`} checked={selected.has(item.id)} onChange={() => toggle(item.id)} /></td>
                <th scope="row"><Link to={pathFor("hive.automation", { id: String(item.id) })}>{item.title}</Link></th>
                <td><BeeChip bees={bees} id={item.bee_id} /></td>
                <td>{triggerWords(item.trigger)}</td>
                <td><Badge tone={badge.tone}>{badge.label}</Badge></td>
                <td>{lastRun(item)}</td>
                <td>{item.next_run_at && item.status === "active" ? clockTime(item.next_run_at, now) : <span className="quiet">—</span>}</td>
                <td>{item.person_key === me ? "You" : item.person_key}</td>
              </tr>;
            })}</tbody>
          </table></div>
          : <ul className="automation-cards" role="list">{shown.map(item => {
            const badge = statusBadge(item.status);
            return <li key={item.id}><Card as="div" className={`automation-card status-${item.status}`}>
              <div className="automation-card-head">
                <input type="checkbox" aria-label={`Select ${item.title}`} checked={selected.has(item.id)} onChange={() => toggle(item.id)} />
                <h2><Link to={pathFor("hive.automation", { id: String(item.id) })}>{item.title}</Link></h2>
                <Badge tone={badge.tone}>{badge.label}</Badge>
              </div>
              <BeeChip bees={bees} id={item.bee_id} />
              <p className="fine">{triggerWords(item.trigger)}</p>
              <p className="fine quiet">Last run: {lastRun(item)}</p>
            </Card></li>;
          })}</ul>}
  </Page>;
}
