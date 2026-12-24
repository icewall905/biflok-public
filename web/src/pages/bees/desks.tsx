// The desks of the bees that used to share one generic page: Planner, Monitor, Homelab, Archivist,
// Worker and Postmaster. Each opens with what that bee is for and puts its own work underneath.
import { useState } from "react";
import type { ReactNode } from "react";

import type { Request } from "../../lib/api";
import { callBeeTool, decisionProblem, useToolRead } from "../../lib/bee-console";
import type { BeeRun } from "../../lib/bees";
import { clockTime, relativeTime } from "../../lib/hive-view";
import { dateFormat } from "../../lib/locale";
import type { ItemPage, ItemSummary, Overview } from "../../lib/mail-triage-types";
import { messageFrom } from "../../lib/mail-triage-view";
import { Link, pathFor } from "../../lib/router";
import { Badge, Button, StatusMessage } from "../../ui";
import { momentOf, Skeleton, Unreadable, useOverview, type Polled } from "../home/shared";
import type { PanelProps } from "./dashboards";

type Tone = "ok" | "warn" | "bad" | "info" | "muted";
const day = dateFormat({ weekday: "long", day: "numeric", month: "long" });
const shortDay = dateFormat({ weekday: "short", day: "numeric", month: "short" });
const plural = (count: number, one: string, many: string) => count === 1 ? `1 ${one}` : `${count.toLocaleString()} ${many}`;

// ── Pieces ──────────────────────────────────────────────────────────────────────────────────

/** The panel that opens a desk: one plain sentence about now, and what you can do about it. */
export function Lead({ says, tone, children }: { says: ReactNode; tone?: Tone; children?: ReactNode }) {
  return <section className={`desk-lead${tone ? ` desk-lead-${tone}` : ""}`}><p className="desk-says">{says}</p>{children}</section>;
}

export function Panel({ title, link, wide = false, children }: { title: string; link?: ReactNode; wide?: boolean; children: ReactNode }) {
  return <section className={`desk-panel${wide ? " desk-panel-wide" : ""}`}><header><h2>{title}</h2>{link}</header>{children}</section>;
}

export function Rows<T>({ read, empty, children }: { read: Polled<T[]>; empty: string; children: (rows: T[]) => ReactNode }) {
  if (!read.data) return read.loading ? <Skeleton rows={3} /> : <Unreadable />;
  return read.data.length ? <>{children(read.data)}</> : <p className="quiet">{empty}</p>;
}

/** A line you type that goes to the bee's own chat. */
function TellBee({ label, placeholder, button, onSend }: { label: string; placeholder: string; button: string; onSend: (text: string) => void }) {
  const [text, setText] = useState("");
  return <form className="desk-tell" onSubmit={event => { event.preventDefault(); if (text.trim()) { onSend(text.trim()); setText(""); } }}>
    <input aria-label={label} placeholder={placeholder} value={text} maxLength={500} onChange={event => setText(event.target.value)} />
    <Button variant="primary" type="submit" disabled={!text.trim()}>{button}</Button>
  </form>;
}

const every = 60_000;

// ── Planner: the day as a line, then what will interrupt it ─────────────────────────────────

type AgendaEvent = { uid: string; summary: string | null; start: string | null; all_day?: boolean; location?: string | null };
type Reminder = { id: number; enabled: boolean; message: string; next_run_at: string; repeats: string | null };
type Watch = { id: number; title: string; status: string; last_result: string | null; last_run_at: string | null; next_run_at: string | null };
type Parcel = { id: number; label: string | null; carrier: string; number: string; status: string; eta: string | null; last_event: string | null };

const parcelName = (item: Parcel) => item.label || `${item.carrier} ${item.number}`;
const onTheWay = (item: Parcel) => !["delivered", "archived"].includes(item.status);

function byDay(events: AgendaEvent[]): Array<[string, AgendaEvent[]]> {
  const days = new Map<string, AgendaEvent[]>();
  for (const event of events) {
    const key = event.start ? shortDay.format(momentOf(event.start)) : "No date";
    days.set(key, [...(days.get(key) ?? []), event]);
  }
  return [...days];
}

function PlannerDesk({ request, ask }: PanelProps) {
  const [range, setRange] = useState<"today" | "week">("today");
  const agenda = useOverview<{ events?: AgendaEvent[]; message?: string }>(request, `/me/calendar?range=${range}`, { every });
  const reminders = useOverview<Reminder[]>(request, "/me/schedules", { every });
  const parcels = useOverview<Parcel[]>(request, "/me/packages", { every });
  const now = Date.now();
  const events = agenda.data?.events ?? [];
  const next = events.find(event => event.start && !event.all_day && Date.parse(event.start) > now);
  const coming = (reminders.data ?? []).filter(item => item.enabled).sort((a, b) => Date.parse(a.next_run_at) - Date.parse(b.next_run_at));
  const moving = (parcels.data ?? []).filter(onTheWay);
  return <>
    <Lead says={!agenda.data ? day.format(new Date()) : next?.start
      ? <>Next up is <strong>{next.summary || "an untitled event"}</strong> at {clockTime(next.start, now)}.</>
      : range === "today" ? "Nothing more on the calendar today." : "Nothing with a time left this week."}>
      <TellBee label="What to be reminded of" placeholder="Water the plants tomorrow at six" button="Remind me" onSend={text => ask(`Remind me: ${text}`)} />
    </Lead>
    <Panel title="Agenda" wide link={<div className="segmented" role="group" aria-label="Agenda range">
      {(["today", "week"] as const).map(id => <button key={id} type="button" aria-pressed={range === id} onClick={() => setRange(id)}>{id === "today" ? "Today" : "This week"}</button>)}</div>}>
      {!agenda.data ? agenda.loading ? <Skeleton rows={4} /> : <Unreadable />
        : agenda.data.message ? <StatusMessage tone="info">{agenda.data.message} <Link to="/me/accounts">Connect an account</Link></StatusMessage>
          : !events.length ? <p className="quiet">{range === "today" ? "A free day." : "A free week."}</p>
            : byDay(events).map(([label, list]) => <div key={label} className="agenda-day">{range === "week" && <h3>{label}</h3>}
              <ol className="agenda-line" role="list">{list.map(event => {
                const past = Boolean(event.start && !event.all_day && Date.parse(event.start) < now);
                return <li key={`${event.uid}-${event.start}`} className={past ? "past" : event === next ? "next" : undefined}>
                  <time>{event.all_day || !event.start ? "All day" : clockOnly.format(new Date(event.start))}</time>
                  <span><strong>{event.summary || "Untitled event"}</strong>{event.location && <span className="quiet">{event.location}</span>}</span></li>;
              })}</ol></div>)}
    </Panel>
    <Panel title="Reminders" link={<Link to="/planner/reminders">All reminders</Link>}>
      <Rows read={{ ...reminders, data: reminders.data && coming }} empty="No reminders coming up.">{rows => <ul className="desk-rows" role="list">{rows.slice(0, 6).map(item =>
        <li key={item.id}><span><strong>{item.message}</strong><span className="quiet">{item.repeats ?? "Once"}</span></span>
          <time dateTime={item.next_run_at}>{clockTime(item.next_run_at, now)}</time></li>)}</ul>}</Rows>
    </Panel>
    <Panel title="On their way to you" link={<Link to="/planner/packages">All packages</Link>}>
      <Rows read={{ ...parcels, data: parcels.data && moving }} empty="No packages on their way.">{rows => <ParcelRows rows={rows.slice(0, 6)} />}</Rows>
    </Panel>
  </>;
}

const clockOnly = dateFormat({ hour: "2-digit", minute: "2-digit" });

function ParcelRows({ rows }: { rows: Parcel[] }) {
  return <ul className="desk-rows" role="list">{rows.map(item => <li key={item.id}>
    <span><strong>{parcelName(item)}</strong><span className="quiet">{item.last_event || item.status.replaceAll("_", " ")}</span></span>
    {item.eta && <time dateTime={item.eta}>{shortDay.format(momentOf(item.eta))}</time>}</li>)}</ul>;
}

// ── Monitor: what it keeps an eye on and what each last saw ─────────────────────────────────

function MonitorDesk(props: PanelProps) {
  const { request, ask } = props;
  const watches = useOverview<Watch[]>(request, "/me/watches", { every });
  const parcels = useOverview<Parcel[]>(request, "/me/packages", { every });
  const active = (watches.data ?? []).filter(item => item.status === "active");
  const moving = (parcels.data ?? []).filter(onTheWay);
  const now = Date.now();
  return <>
    <Lead says={!watches.data ? "Reading your watches…" : active.length
      ? `Keeping an eye on ${plural(active.length, "thing", "things")} for you.` : "Not watching anything yet."}>
      <TellBee label="What to watch" placeholder="Tell me when the concert tickets go on sale" button="Watch this" onSend={text => ask(`Set up a watch: ${text}`)} />
    </Lead>
    <Panel title="Watches" wide link={<Link to="/planner/watches">Manage watches</Link>}>
      <Rows read={{ ...watches, data: watches.data && active }} empty="Describe something above and it checks again and again until it changes.">{rows =>
        <ul className="watch-wall" role="list">{rows.map(item => <li key={item.id}><h3>{item.title}</h3>
          <p>{item.last_result || "Waiting for its first look."}</p>
          <p className="quiet fine">{item.last_run_at ? `Looked ${relativeTime(item.last_run_at, now)}` : "Not looked yet"}{item.next_run_at && `, again ${clockTime(item.next_run_at, now)}`}</p></li>)}</ul>}</Rows>
    </Panel>
    <Panel title="Parcels" link={<Link to="/planner/packages">All packages</Link>}>
      <Rows read={{ ...parcels, data: parcels.data && moving }} empty="No packages on their way.">{rows => <ParcelRows rows={rows.slice(0, 8)} />}</Rows>
    </Panel>
    <LabPanel {...props} />
  </>;
}

// ── Homelab: is anything broken, what waits for you, what changed ───────────────────────────

type LabItem = { what?: string; host?: string; service?: string; why?: string; severity?: string; tickets?: unknown };
type LabSection = { count: number; items?: LabItem[] };

/** The hub names one section after its owner, so it is matched by prefix. */
const SECTION_WORDS: Array<[RegExp, string]> = [
  [/^act_now$/, "Broken now"], [/^needs_/, "Waiting for you"], [/^agent_problems?$/, "Agents in trouble"], [/^in_progress$/, "Being worked on"],
  [/^patchable$/, "Ready to patch"], [/^likely_resolved$/, "Probably fixed"], [/^waiting_on_vendor$/, "Waiting for a vendor"], [/^scheduled$/, "Scheduled"],
];
const labSections = (data: Record<string, unknown> | null): Record<string, LabSection> => (data?.sections as Record<string, LabSection> | undefined) ?? {};
const labState = (data: Record<string, unknown> | null) => {
  const sections = labSections(data);
  return { broken: sections.act_now?.count ?? 0,
    waiting: Object.entries(sections).filter(([name]) => name.startsWith("needs_")).reduce((sum, [, section]) => sum + section.count, 0) };
};

function LabRows({ items, ask }: { items: LabItem[]; ask: (text: string) => void }) {
  return <ul className="desk-rows" role="list">{items.map((item, index) => {
    const what = item.what || item.service || item.host || "An open item";
    return <li key={index}><span><strong>{what}</strong><span className="quiet">{[item.host, item.why].filter(value => value && value !== what).join(": ")}</span></span>
      <Button variant="link" onClick={() => ask(`Explain this and what I should do: ${what}${item.host ? ` on ${item.host}` : ""}`)}>Explain</Button></li>;
  })}</ul>;
}

function LabProblem({ text, reload }: { text: string; reload: () => void }) {
  return <><StatusMessage tone="warn">{text}</StatusMessage><div className="button-line"><Link to="/me/accounts">Connected accounts</Link><Button variant="link" onClick={reload}>Try again</Button></div></>;
}

function LabPanel({ request, bee, console, ask }: PanelProps) {
  const brief = useToolRead(request, bee.id, console, "syndex.brief");
  if (!brief.available) return null;
  const broken = labSections(brief.data).act_now?.items ?? [];
  return <Panel title="Homelab">
    {brief.problem ? <LabProblem text={brief.problem} reload={brief.reload} /> : !brief.data ? <Skeleton rows={2} />
      : broken.length ? <LabRows items={broken} ask={ask} /> : <p className="quiet">Nothing is broken right now.</p>}
  </Panel>;
}

function HomelabDesk({ request, bee, console, ask }: PanelProps) {
  const brief = useToolRead(request, bee.id, console, "syndex.brief");
  const changes = useToolRead(request, bee.id, console, "syndex.changes");
  const { broken, waiting } = labState(brief.data);
  const sections = Object.entries(labSections(brief.data));
  const words = (name: string) => SECTION_WORDS.find(([pattern]) => pattern.test(name))?.[1] ?? name.replaceAll("_", " ");
  const events = Object.values(changes.data ?? {}).find((value): value is Array<Record<string, unknown>> =>
    Array.isArray(value) && value.length > 0 && typeof value[0] === "object") ?? [];
  if (!brief.available) return <Lead says={bee.enabled ? `${bee.name} has no way to read the servers yet.` : `${bee.name} is switched off.`}>
    <div className="button-line"><Link className="action" to={bee.enabled ? "/me/accounts" : `/bees/${bee.id}/setup`}>{bee.enabled ? "Connect Syndex" : "Open setup"}</Link></div></Lead>;
  if (brief.problem) return <Lead says="The servers can't be read right now." tone="warn"><LabProblem text={brief.problem} reload={brief.reload} /></Lead>;
  if (!brief.data) return <Lead says="Reading the servers…" />;
  return <>
    <Lead tone={broken ? "bad" : waiting ? "warn" : "ok"} says={broken ? `${plural(broken, "thing is", "things are")} broken right now.`
      : waiting ? `Everything runs. ${plural(waiting, "item waits", "items wait")} for you.` : "Everything is running."}>
      <ul className="lab-counts" role="list">{sections.map(([name, section]) => <li key={name} className={section.count ? undefined : "none"}><strong>{section.count}</strong> {words(name)}</li>)}</ul>
      <div className="button-line"><Button onClick={brief.reload} busy={brief.loading}>Check again</Button></div>
    </Lead>
    {sections.filter(([, section]) => section.items?.length).map(([name, section]) => <Panel key={name} title={words(name)}>
      <LabRows items={section.items!} ask={ask} />
      {section.count > section.items!.length && <Button variant="link" onClick={() => ask(`List everything under "${words(name)}".`)}>{`Ask for all ${section.count}`}</Button>}</Panel>)}
    {changes.available && <Panel title="Last 24 hours">{changes.problem ? <p className="quiet">{changes.problem}</p> : !changes.data ? <Skeleton rows={3} />
      : events.length ? <ul className="desk-rows" role="list">{events.slice(0, 8).map((item, index) => {
        const text = (...keys: string[]) => keys.map(key => item[key]).find(value => typeof value === "string" && value) as string | undefined;
        const title = text("what", "title", "summary", "text", "detail", "kind") ?? "A change";
        const at = text("at", "when", "time", "created_at");
        const host = text("host", "ci", "name");
        return <li key={index}><span><strong>{title}</strong>{host && host !== title && <span className="quiet">{host}</span>}</span>
          {at && !Number.isNaN(Date.parse(at)) && <time dateTime={at}>{relativeTime(at, Date.now())}</time>}</li>;
      })}</ul> : <p className="quiet">Nothing changed.</p>}</Panel>}
  </>;
}

// ── Archivist: memories to approve, a search through them, and the lists ─────────────────────

type Memory = { id: number; content: string; category: string; updated_at: string };

function MemoryInbox({ request, read }: { request: Request; read: Polled<Memory[]> }) {
  const [busy, setBusy] = useState<number | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  async function answer(item: Memory, action: "approve" | "reject") {
    setBusy(item.id);
    setProblem(null);
    try { await request(`/me/memories/${action}`, { memory_id: item.id, updated_at: item.updated_at }); read.refresh(); }
    catch (error) { setProblem((error as Error).message); }
    finally { setBusy(null); }
  }
  return <>{problem && <StatusMessage tone="warn">{problem}</StatusMessage>}
    <Rows read={read} empty="Nothing waits for your approval.">{rows => <ul className="memory-cards" role="list">{rows.slice(0, 6).map(item => <li key={item.id}>
      <p>{item.content}</p><div className="button-line"><Button variant="primary" busy={busy === item.id} onClick={() => void answer(item, "approve")}>Keep</Button>
        <Button busy={busy === item.id} onClick={() => void answer(item, "reject")}>Discard</Button></div></li>)}</ul>}</Rows></>;
}

function ListPanel({ request, bee, console }: PanelProps) {
  const read = useToolRead(request, bee.id, console, "lists.show");
  const may = (tool: string) => console.tools.some(item => item.id === tool);
  const [name, setName] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  if (!read.available) return null;
  const items = ((read.data?.items as Array<{ summary?: string; name?: string; item?: string; status?: string }> | undefined) ?? []).filter(item => item.status !== "completed");
  async function change(tool: string, item: string) {
    setBusy(item);
    setProblem(null);
    try {
      const issue = decisionProblem(await callBeeTool(request, bee.id, tool, { item }));
      setProblem(issue);
      if (!issue) { if (tool === "lists.add") setName(""); read.reload(); }
    } catch (error) { setProblem((error as Error).message); } finally { setBusy(null); }
  }
  return <Panel title={typeof read.data?.name === "string" ? read.data.name : "Shopping list"}>
    {may("lists.add") && <form className="desk-tell" onSubmit={event => { event.preventDefault(); if (name.trim()) void change("lists.add", name.trim()); }}>
      <input aria-label="Item to add" placeholder="Add an item" maxLength={100} value={name} onChange={event => setName(event.target.value)} />
      <Button type="submit" busy={busy !== null && busy === name.trim()} disabled={!name.trim()}>Add</Button></form>}
    {(problem || read.problem) && <StatusMessage tone="warn">{problem ?? read.problem}</StatusMessage>}
    {!read.data ? read.loading && <Skeleton rows={3} /> : items.length ? <ul className="tick-list" role="list">{items.slice(0, 15).map((item, index) => {
      const text = item.summary ?? item.name ?? item.item ?? "";
      return <li key={`${text}-${index}`}>{may("lists.complete") ? <label><input type="checkbox" checked={busy === text} disabled={busy !== null} onChange={() => void change("lists.complete", text)} />{text}</label> : text}</li>;
    })}</ul> : !read.problem && <p className="quiet">The list is empty.</p>}
  </Panel>;
}

function ArchivistDesk(props: PanelProps) {
  const { request, bee, console, ask } = props;
  const pending = useOverview<Memory[]>(request, "/me/memories?status=pending", { every });
  const [q, setQ] = useState("");
  const [found, setFound] = useState<Memory[] | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const talks = useToolRead(request, bee.id, console, "conversation.recent");
  const conversations = (talks.data?.conversations as Array<{ title: string; when: string }> | undefined) ?? [];
  const waiting = pending.data?.length ?? 0;
  async function search() {
    setProblem(null);
    try { setFound(await request<Memory[]>(`/me/memories?status=active&query=${encodeURIComponent(q.trim().slice(0, 128))}`)); }
    catch (error) { setProblem((error as Error).message); }
  }
  return <>
    <Lead says={!pending.data ? "Looking through what Biflok remembers." : waiting ? `${plural(waiting, "new memory waits", "new memories wait")} for you to keep or discard.` : "Your memories are in order."}>
      <form className="desk-tell" role="search" onSubmit={event => { event.preventDefault(); if (q.trim()) void search(); }}>
        <input type="search" aria-label="Search your memories" placeholder="Birthdays, allergies, the car" value={q} onChange={event => { setQ(event.target.value); if (!event.target.value) setFound(null); }} />
        <Button variant="primary" type="submit" disabled={!q.trim()}>Search memories</Button></form>
      <div aria-live="polite">{problem && <StatusMessage tone="warn">{problem}</StatusMessage>}
        {found && (found.length ? <ul className="desk-rows" role="list">{found.slice(0, 10).map(item => <li key={item.id}><span>{item.content}</span><Badge>{item.category}</Badge></li>)}</ul>
          : <p className="quiet">Nothing remembered about that.</p>)}</div>
    </Lead>
    <Panel title="Keep or discard" wide link={<Link to="/me/knowledge">Everything it knows</Link>}><MemoryInbox request={request} read={pending} /></Panel>
    <ListPanel {...props} />
    {talks.available && <Panel title="Recent conversations">{talks.problem ? <p className="quiet">{talks.problem}</p> : !talks.data ? <Skeleton rows={3} />
      : conversations.length ? <ul className="desk-rows" role="list">{conversations.slice(-6).reverse().map((item, index) => <li key={index}><span><strong>{item.title}</strong><span className="quiet">{item.when}</span></span>
        <Button variant="link" onClick={() => ask(`What did we say about "${item.title}"?`)}>Recall</Button></li>)}</ul> : <p className="quiet">No recent conversations.</p>}</Panel>}
  </>;
}

// ── Worker: hand it a job, see what it finished ─────────────────────────────────────────────

const JOBS = ["Draft a polite reply that says no", "Summarise a web page for me", "Turn these notes into a checklist"];

function WorkerDesk(props: PanelProps) {
  const { request, bee, ask } = props;
  const runs = useOverview<{ runs: BeeRun[] }>(request, `/hive/bees/${encodeURIComponent(bee.id)}/runs?limit=30`, { every });
  const [job, setJob] = useState("");
  const now = Date.now();
  const failed = (runs.data?.runs ?? []).filter(run => run.error).length;
  return <>
    <Lead says="Hand over an odd job.">
      <form className="job-bench" onSubmit={event => { event.preventDefault(); if (job.trim()) { ask(job.trim()); setJob(""); } }}>
        <textarea aria-label="The job" rows={4} maxLength={4000} placeholder="Say what you need done, and paste anything it should work from." value={job} onChange={event => setJob(event.target.value)} />
        <div className="button-line"><Button variant="primary" type="submit" disabled={!job.trim() || !bee.enabled}>Hand over</Button>
          {JOBS.map(text => <Button key={text} variant="link" onClick={() => setJob(`${text}: `)}>{text}</Button>)}</div></form>
    </Lead>
    <Panel title="Finished lately" wide link={<Link to={pathFor("hive.bee.runs", { id: bee.id })}>All runs</Link>}>
      {failed > 0 && <p className="quiet">{plural(failed, "recent run", "recent runs")} failed.</p>}
      <Rows read={{ ...runs, data: runs.data?.runs }} empty="It hasn't run an automation yet.">{rows => <ul className="desk-rows" role="list">{rows.slice(0, 8).map(run =>
        <li key={run.id}><span><strong><Link to={pathFor("hive.automation.run", { id: String(run.automation_id), run: String(run.id) })}>{run.automation_title}</Link></strong>
          <span className="quiet">{run.error || run.summary || run.outcome.replaceAll("_", " ")}</span></span>
          <time dateTime={run.started_at}>{relativeTime(run.started_at, now)}</time></li>)}</ul>}</Rows></Panel>
    <ListPanel {...props} />
  </>;
}

// ── Postmaster: how much mail it kept away from you, and what got through ───────────────────

function PostmasterDesk({ request }: PanelProps) {
  const overview = useOverview<Overview>(request, "/mail-triage/overview?profile=all&range=24h", { every });
  const important = useOverview<ItemPage>(request, "/mail-triage/items?decision=important&limit=8", { every });
  const unsure = useOverview<ItemPage>(request, "/mail-triage/items?decision=upgraded&limit=6", { every });
  const now = Date.now();
  const totals = overview.data?.totals;
  const boxes = overview.data?.profiles ?? [];
  const share = totals?.handled ? Math.round(totals.not_important / totals.handled * 100) : 0;
  const rows = (items: ItemSummary[]) => <ul className="desk-rows" role="list">{items.map(item => <li key={item.id}>
    <span><strong><Link to={`/mail/items/${item.id}`}>{item.subject || "(no subject)"}</Link></strong><span className="quiet">{messageFrom(item)}</span></span>
    <time dateTime={item.received_at}>{clockTime(item.received_at, now)}</time></li>)}</ul>;
  if (overview.data && !boxes.length) return <Lead says="No mailbox to read yet.">
    <p>Pick a mailbox and say what matters to you. Postmaster reads new mail and tells you only about that.</p>
    <div className="button-line"><Link className="action" to="/mail/settings">Set up a mailbox</Link></div></Lead>;
  return <>
    <Lead says={!totals ? overview.loading ? "Reading today's mail…" : "The mail log can't be read right now." : totals.handled
      ? `Read ${plural(totals.handled, "message", "messages")} since yesterday and kept ${totals.not_important.toLocaleString()} away from you.` : "No new mail in the last 24 hours."}>
      {totals && totals.handled > 0 && <div className="mail-split" role="img" aria-label={`${share}% kept quiet, ${100 - share}% raised or waiting`}><span style={{ width: `${100 - share}%` }} /></div>}
      <div className="button-line"><Link className="action" to="/mail">Open mail</Link><Link to="/mail/settings">What counts as important</Link><Link to="/mail/activity">Every decision</Link></div>
    </Lead>
    <Panel title="Got through to you" wide><Rows read={{ ...important, data: important.data?.items }} empty="No important mail lately.">{rows}</Rows></Panel>
    <Panel title="It wasn't sure"><p className="quiet fine">Raised to be safe. Open one and correct it, so it learns.</p>
      <Rows read={{ ...unsure, data: unsure.data?.items }} empty="No doubts lately.">{rows}</Rows></Panel>
    <Panel title="Mailboxes" link={<Link to="/mail/settings">Settings</Link>}><Rows read={{ ...overview, data: overview.data && boxes }} empty="None yet.">{list => <ul className="desk-rows" role="list">{list.map(box => <li key={box.id}>
      <span><strong>{box.name}</strong><span className="quiet">{box.last_error || (box.last_poll_at ? `Read ${relativeTime(box.last_poll_at, now)}` : "Not read yet")}</span></span>
      <Badge tone={box.last_error || box.status === "error" ? "bad" : "ok"}>{box.last_error || box.status === "error" ? "Problem" : box.dry_run ? "Trial run" : "Working"}</Badge></li>)}</ul>}</Rows></Panel>
  </>;
}

export const DESKS: Record<string, (props: PanelProps) => ReactNode> = {
  planner: PlannerDesk, sentinel: MonitorDesk, homelab: HomelabDesk, archivist: ArchivistDesk, worker: WorkerDesk, postmaster: PostmasterDesk,
};
