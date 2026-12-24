// The board at the top of Overview: the bees and what they are doing, the last important mail, the
// week ahead, and research and team runs. Every row opens the thing itself: a mail opens in Mail,
// an event on its day in Calendar. Each panel reads its own endpoint and hides itself on 403.
import { useState, type ReactNode } from "react";

import type { Request } from "../../lib/api";
import {
  addDays, type CalendarEvent, calendarLink, clockOf, dayOf, eventKey, eventsOn, type EventsPage, longDate, nowIn,
  spanOf, tintOf, tintStyle, WEEKDAYS, weekdayOf, withCalendars,
} from "../../lib/calendar-view";
import { RUNNING, statusText, stepIndex, type ResearchSummary } from "../../lib/hive-research";
import { beeLine, clockTime, relativeTime, type HiveBee, type HiveLive } from "../../lib/hive-view";
import type { ItemPage, ItemSummary, Overview as MailOverview, Profile } from "../../lib/mail-triage-types";
import { mailLink, messageFrom } from "../../lib/mail-triage-view";
import { senderInitials } from "../mail-triage/message";
import { Link } from "../../lib/router";
import type { Team, TeamRunStatus } from "../../lib/teams";
import { BeePortrait } from "../../ui/mascot";
import { MemberCluster } from "../hive/teams";
import { Skeleton, Unreadable, number, useOverview, type Polled } from "./shared";

type OnAuth = (error: unknown) => void;
type PanelProps = { request: Request; onAuth: OnAuth };

const count = (value: number, one: string, many: string) => `${number.format(value)} ${value === 1 ? one : many}`;

function Panel({ name, title, note, tone, to, open, children }: {
  name: string; title: string; note?: ReactNode; tone?: "warn" | "bad"; to: string; open: string; children: ReactNode;
}) {
  return <section className={`board-panel board-${name}`} aria-labelledby={`board-${name}`}>
    <header className="board-head">
      <h2 id={`board-${name}`}>{title}</h2>
      <Link className="board-open" to={to}>{open}</Link>
      {note && <p className={tone}>{note}</p>}
    </header>
    {children}
  </section>;
}

const Quiet = ({ children }: { children: ReactNode }) => <p className="board-quiet">{children}</p>;

// ── Bees ──────────────────────────────────────────────────────────────────────────────────────

/** States in which a bee is resting; every other state means it is doing something. */
const RESTING = new Set(["idle", "done", "asleep", "pottering", "probe_quiet", "paused"]);

/** The bees doing something, the ones that need a person first. */
export const activeBees = (bees: readonly HiveBee[] | undefined) =>
  (bees ?? []).filter(bee => !RESTING.has(bee.state) && bee.kind !== "pet")
    .sort((a, b) => Number(b.state === "needs_you") - Number(a.state === "needs_you"));

const beePath = (bee: HiveBee) => `/hive/bees/${encodeURIComponent(bee.id)}`;

function BeesPanel({ live }: { live: Polled<HiveLive> }) {
  if (live.denied) return null;
  const now = Date.now();
  const data = live.data;
  const busy = activeBees(data?.bees);
  const resting = (data?.bees ?? []).filter(bee => RESTING.has(bee.state) && bee.kind !== "pet");
  const needs = busy.filter(bee => bee.state === "needs_you").length;
  const working = busy.length - needs;
  const note = !data ? null : data.paused ? "The Hive is paused. No bee starts new work until you resume it."
    : [needs && `${count(needs, "bee needs", "bees need")} you`, working && `${number.format(working)} working`,
      `${count(data.counts?.runs_today ?? 0, "run", "runs")} today`].filter(Boolean).join(", ");
  return <Panel name="bees" title="Bees" to="/hive" open="Open the Hive" note={note}
    tone={data?.paused || needs ? "warn" : undefined}>
    {live.loading && !data ? <Skeleton rows={2} />
      : !data ? <Unreadable />
        : <>
          {busy.length > 0 && <ul className="board-comb">
            {busy.slice(0, 8).map(bee => <li key={bee.id}>
              <Link to={beePath(bee)} className={`board-bee${bee.state === "needs_you" ? " needs-you" : ""}`}>
                <BeePortrait bee={bee} size={56} />
                <span className="board-text"><strong>{bee.name}</strong><span>{beeLine(bee, now)}</span></span>
              </Link>
            </li>)}
          </ul>}
          {busy.length > 8 && <Link className="board-more" to="/hive">{`Show ${busy.length - 8} more`}</Link>}
          {resting.length > 0 && <div className="board-resting">
            <span>{busy.length ? "Resting" : "Every bee is resting"}</span>
            {resting.map(bee => <Link key={bee.id} to={beePath(bee)} aria-label={`${bee.name}, resting`} title={bee.name}>
              <BeePortrait bee={bee} size={28} />
            </Link>)}
          </div>}
          {!data.bees.length && <Quiet>No bees yet. Add one in the Hive.</Quiet>}
        </>}
  </Panel>;
}

// ── Mail ──────────────────────────────────────────────────────────────────────────────────────

/** The newest important mail from both lists, without what the person has since called unimportant. */
export function latestImportant(pages: readonly (ItemPage | undefined)[], limit = 5): ItemSummary[] {
  return pages.flatMap(page => page?.items ?? []).filter(item => item.user_verdict !== "not_important")
    .sort((a, b) => Date.parse(b.received_at) - Date.parse(a.received_at) || b.id - a.id).slice(0, limit);
}

/** Opens the message in Mail; Postmaster's own page when the mailbox place is not known. */
export function mailItemLink(item: ItemSummary, profiles: readonly Profile[] | undefined): string {
  const profile = profiles?.find(entry => entry.id === item.profile_id);
  return item.uid && profile?.account_id
    ? mailLink({ accountId: profile.account_id, folder: profile.folder, uid: item.uid }) : `/mail/items/${item.id}`;
}

function MailPanel({ request, onAuth }: PanelProps) {
  const every = 120_000;
  const overview = useOverview<MailOverview>(request, "/mail-triage/overview?profile=all&range=24h", { onAuth, every });
  const important = useOverview<ItemPage>(request, "/mail-triage/items?decision=important&limit=8", { onAuth, every });
  // Mail raised to important because Postmaster was unsure has a decision of its own.
  const upgraded = useOverview<ItemPage>(request, "/mail-triage/items?decision=upgraded&limit=8", { onAuth, every });
  const profiles = useOverview<Profile[]>(request, "/mail-triage/profiles", { onAuth, every: 300_000 });
  if (overview.denied || important.denied) return null;
  const now = Date.now();
  const data = overview.data;
  const items = latestImportant([important.data, upgraded.data]);
  const broken = data?.profiles.filter(profile => profile.status === "error" || profile.last_error) ?? [];
  const attention = data?.attention.length ?? 0;
  return <Panel name="mail" title="Important mail" to="/mail" open="Open mailbox"
    tone={broken.length ? "bad" : undefined}
    note={broken.length ? `${broken.map(profile => profile.name).join(", ")} can't be read right now.`
      : data?.profiles.length ? `${number.format(data.totals.important)} important of ${count(data.totals.handled, "message", "messages")} in the last 24 hours` : null}>
    {important.loading && !important.data ? <Skeleton rows={4} />
      : !important.data ? <Unreadable />
        : items.length ? <ul className="board-list">
          {items.map(item => <li key={item.id}>
            <Link to={mailItemLink(item, profiles.data)} className="board-row">
              <span className="board-sender" aria-hidden="true">{senderInitials(messageFrom(item))}</span>
              <span className="board-text"><strong>{item.subject || "(no subject)"}</strong><span>{messageFrom(item)}</span></span>
              <time className="board-time" dateTime={item.received_at}>{clockTime(item.received_at, now)}</time>
            </Link>
          </li>)}
        </ul>
          : data && !data.profiles.length
            ? <Quiet>Postmaster isn't watching a mailbox yet. <Link to="/mail/settings">Set one up</Link> to see important mail here.</Quiet>
            : <Quiet>No important mail yet. Messages Postmaster marks as important show up here.</Quiet>}
    {attention > 0 && <Link className="board-more" to="/mail/postmaster">
      {`Review ${count(attention, "message that needs", "messages that need")} a look`}</Link>}
  </Panel>;
}

// ── Calendar ──────────────────────────────────────────────────────────────────────────────────

/** A day's events; on the current day, only those not over yet. `now` is a wall moment. */
export function remaining(events: CalendarEvent[], day: string, now: number): CalendarEvent[] {
  return eventsOn(events, day).filter(event => {
    const [start, end] = spanOf(event);
    return event.all_day || day !== dayOf(now) || Math.max(start, end) >= now;
  });
}

/** The week's events under the day each is first seen on; one that runs for days is listed once. */
export function weekAgenda(events: CalendarEvent[], days: readonly string[], now: number, limit = 6) {
  const seen = new Set<string>();
  const all = days.flatMap(day => remaining(events, day, now).filter(event => {
    const key = eventKey(event);
    return !seen.has(key) && Boolean(seen.add(key));
  }).map(event => ({ day, event })));
  const groups: { day: string; events: CalendarEvent[] }[] = [];
  for (const { day, event } of all.slice(0, limit)) {
    if (groups.at(-1)?.day !== day) groups.push({ day, events: [] });
    groups.at(-1)!.events.push(event);
  }
  return { groups, more: Math.max(0, all.length - limit) };
}

function eventTime(event: CalendarEvent, day: string): string {
  const [start] = spanOf(event);
  return event.all_day || dayOf(start) < day ? "All day" : clockOf(start);
}

/** Which calendar an event is in, and where it is. */
function EventDetail({ event }: { event: CalendarEvent }) {
  const detail = [event.calendar_name, event.location].filter(Boolean).join(", ");
  return detail ? <span>{detail}</span> : null;
}

function CalendarPanel({ request, onAuth }: PanelProps) {
  const [chosen, setChosen] = useState<string | null>(null);
  const [zone, setZone] = useState<string | null>(null);
  const now = nowIn(zone);
  const today = dayOf(now);
  const page = useOverview<EventsPage>(request, `/calendar/events?start=${today}&end=${addDays(today, 7)}`,
    { onAuth, every: 300_000 });
  if (page.data?.timezone && page.data.timezone !== zone) setZone(page.data.timezone);
  if (page.denied) return null;
  const events = page.data ? withCalendars(page.data) : [];
  const days = Array.from({ length: 7 }, (_, index) => addDays(today, index));
  const byDay = new Map(days.map(day => [day, remaining(events, day, now)]));
  // The whole week until a day is picked; picking it again goes back to the week.
  const day = chosen && byDay.has(chosen) ? chosen : null;
  const { groups, more } = weekAgenda(events, day ? [day] : days, now);
  const dayName = (entry: string) => entry === today ? "Today" : entry === addDays(today, 1) ? "Tomorrow" : longDate(entry);
  return <Panel name="calendar" title="Calendar" to={calendarLink(day ?? today)} open="Open calendar"
    note={page.data ? day ? dayName(day) : "Next 7 days" : null}>
    {page.loading && !page.data ? <Skeleton rows={4} />
      : !page.data ? <Quiet>Couldn't read your calendar. Check the connection in <Link to="/me/calendar/settings">Calendar settings</Link>.</Quiet>
        : <>
          <div className="board-week" role="group" aria-label="Pick a day">
            {days.map(entry => {
              const total = byDay.get(entry)?.length ?? 0;
              return <button key={entry} type="button" aria-pressed={entry === day} onClick={() => setChosen(entry === day ? null : entry)}
                className={`board-day${total ? " has-events" : ""}`}
                aria-label={`${longDate(entry)}, ${total ? count(total, "event", "events") : "nothing planned"}`}>
                <span>{WEEKDAYS[weekdayOf(entry)]}</span><strong>{Number(entry.slice(8))}</strong><i aria-hidden="true" />
              </button>;
            })}
          </div>
          {groups.map(group => <div key={group.day}>
            {!day && <h3 className="board-date">{dayName(group.day)}</h3>}
            <ul className="board-list">
              {group.events.map(event => <li key={eventKey(event)}>
                <Link to={calendarLink(group.day, event)} className={`board-row board-event tint-${tintOf(event)}`} style={tintStyle(event)}>
                  <span className="board-time">{eventTime(event, group.day)}</span>
                  <i aria-hidden="true" />
                  <span className="board-text"><strong>{event.summary || "Untitled event"}</strong>
                    <EventDetail event={event} /></span>
                </Link>
              </li>)}
            </ul>
          </div>)}
          {!groups.length && <Quiet>{!day ? "Nothing in the next 7 days." : day === today ? "Nothing more today." : "Nothing planned."}</Quiet>}
          {more > 0 && <Link className="board-more" to={calendarLink(day ?? today)}>{`Show ${more} more`}</Link>}
        </>}
  </Panel>;
}

// ── Research ──────────────────────────────────────────────────────────────────────────────────

function Steps({ done, of }: { done: number; of: number }) {
  return <span className="board-steps" role="img" aria-label={`Step ${Math.min(done + 1, of)} of ${of}`}>
    {Array.from({ length: of }, (_, index) => <span key={index}
      className={index < done ? "done" : index === done ? "now" : undefined} />)}
  </span>;
}

function ResearchPanel({ request, onAuth }: PanelProps) {
  const list = useOverview<{ reports: ResearchSummary[] }>(request, "/hive/research?limit=6", { onAuth, every: 15_000 });
  if (list.denied) return null;
  const now = Date.now();
  const reports = list.data?.reports ?? [];
  const running = reports.filter(report => RUNNING.includes(report.status));
  const shown = [...running, ...reports.filter(report => !RUNNING.includes(report.status))].slice(0, 3);
  return <Panel name="research" title="Research" to="/hive/research" open="Open research"
    note={list.data ? running.length ? `${number.format(running.length)} in progress` : "Nothing in progress" : null}>
    {list.loading && !list.data ? <Skeleton rows={3} />
      : !list.data ? <Unreadable />
        : !shown.length ? <Quiet>Ask a question in Research and the report shows up here.</Quiet>
          : <ul className="board-list">
            {shown.map(report => {
              const active = RUNNING.includes(report.status);
              return <li key={report.id}>
                <Link to={`/hive/research/${report.id}`} className="board-row board-plain">
                  <span className="board-text board-question"><strong>{report.question}</strong>
                    <span>{statusText(report.status)}</span>
                    {active && <Steps done={stepIndex(report.status)} of={4} />}</span>
                  <span className="board-time">{relativeTime(report.finished_at ?? report.created_at, now)}</span>
                </Link>
              </li>;
            })}
          </ul>}
  </Panel>;
}

// ── Teams ─────────────────────────────────────────────────────────────────────────────────────

type TeamRunRow = { id: number; team_id: string; team_name: string | null; question: string;
  status: TeamRunStatus; round: number; created_at: string; finished_at: string | null };

const TEAM_STATUS: Record<TeamRunStatus, string> = {
  queued: "is waiting to start", running: "is discussing", done: "answered", partial: "answered in part",
  failed: "couldn't answer", cancelled: "was cancelled",
};
const atWork = (run: TeamRunRow) => run.status === "queued" || run.status === "running";

function TeamsPanel({ request, onAuth }: PanelProps) {
  const list = useOverview<{ runs: TeamRunRow[] }>(request, "/hive/team-runs?limit=6", { onAuth, every: 15_000 });
  const teams = useOverview<{ teams: Team[] }>(request, "/hive/teams", { onAuth, every: 300_000 });
  if (list.denied) return null;
  const now = Date.now();
  const runs = list.data?.runs ?? [];
  const working = runs.filter(atWork).length;
  const membersOf = (id: string) => teams.data?.teams?.find(team => team.id === id)?.members ?? [];
  return <Panel name="teams" title="Teams" to="/hive/teams" open="Open teams"
    note={list.data ? working ? `${number.format(working)} at work` : "No team is at work" : null}>
    {list.loading && !list.data ? <Skeleton rows={3} />
      : !list.data ? <Unreadable />
        : !runs.length ? <Quiet>Ask a team a question and its answer shows up here.</Quiet>
          : <ul className="board-list">
            {runs.slice(0, 3).map(run => <li key={run.id}>
              <Link to={`/hive/team-runs/${run.id}`} className="board-row">
                <MemberCluster members={membersOf(run.team_id).slice(0, 3)} size={26} />
                <span className="board-text board-question"><strong>{run.question}</strong>
                  <span>{`${run.team_name ?? run.team_id} ${TEAM_STATUS[run.status] ?? run.status}${run.status === "running" && run.round > 0 ? `, round ${run.round}` : ""}`}</span></span>
                <span className="board-time">{relativeTime(run.finished_at ?? run.created_at, now)}</span>
              </Link>
            </li>)}
          </ul>}
  </Panel>;
}

// ── The board ─────────────────────────────────────────────────────────────────────────────────

/** Admin panels: every endpoint here is an admin route, and each panel hides itself on 403. */
export function Widgets({ request, onAuth, live }: PanelProps & { live: Polled<HiveLive> }) {
  return <div className="board">
    <BeesPanel live={live} />
    <MailPanel request={request} onAuth={onAuth} />
    <CalendarPanel request={request} onAuth={onAuth} />
    <ResearchPanel request={request} onAuth={onAuth} />
    <TeamsPanel request={request} onAuth={onAuth} />
  </div>;
}
