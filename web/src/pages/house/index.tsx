// House (admin): what Home Assistant reported, the rules it can start and the routines found in it.
// Everything is off until it is switched on here, and a rule only records until it is switched on too.
import { useEffect, useState } from "react";

import type { PageProps, Request } from "../../lib/api";
import { problemOf } from "../../lib/automations";
import { date } from "../../lib/format";
import { relativeTime } from "../../lib/hive-view";
import { CAUSE_WORDS, duration, houseWords, OUTCOME_WORDS, ruleProblem, type HouseTrigger } from "../../lib/house-view";
import { Link } from "../../lib/router";
import { Badge, Button, Card, ConfirmButton, EmptyState, NumberField, Page, StatusMessage, Toggle } from "../../ui";

type Settings = { enabled: boolean; retention_days: number; daily_messages: number };
type Overview = {
  settings: Settings; events: number; first_event_at: string | null; last_event_at: string | null;
  last_contact_at: string | null; entities: number; dropped: number; delay_p95_seconds: number | null; bytes: number;
};
type Rule = {
  id: number; title: string; status: string; trigger: HouseTrigger; live: boolean; changed_since_live: boolean;
  owner_is_admin: boolean; due_at: string | null; last_fired_at: string | null; updated_by: string | null;
};
type Message = {
  id: number; title: string; entity_id: string; state: string; held_seconds: number; message: string | null;
  outcome: string; helpful: boolean | null; fired_at: string;
};
type Pattern = { id: number; sentence: string; hits: number; chances: number; kind: string; answer: "agree" | "not_now" | "never" | null };
type HouseEvent = { id: number; entity_id: string; old_state: string; new_state: string; at: string; cause: string };
type Timeline = { events: HouseEvent[]; gaps: { dropped: number; at: string }[]; next: number | null };
type Tested = { days: number; events: number; count: number; firings: { at: string; message: string | null }[] };

/** Load something now and again on demand; a failure goes to the console's own error line. */
function useLoaded<T>(request: Request, errors: (error: unknown) => void, path: string) {
  const [value, setValue] = useState<T | null>(null);
  const load = () => request<T>(path).then(setValue).catch(errors);
  useEffect(() => { void load(); }, [request, path]);
  return [value, load] as const;
}

export function HousePage({ request, errors }: PageProps) {
  const [overview, loadOverview] = useLoaded<Overview>(request, errors, "/house");
  const [rules, loadRules] = useLoaded<{ rules: Rule[] }>(request, errors, "/house/rules");
  const [messages, loadMessages] = useLoaded<{ messages: Message[] }>(request, errors, "/house/messages");
  return <Page title="House">
    {overview && <SettingsCard key={JSON.stringify(overview.settings)} overview={overview} request={request} onSaved={loadOverview} />}
    <RulesCard rules={rules?.rules ?? null} request={request} onChanged={loadRules} />
    <MessagesCard messages={messages?.messages ?? null} request={request}
      onChanged={async () => { await Promise.all([loadMessages(), loadRules()]); }} />
    <PatternsCard request={request} errors={errors} />
    <TimelineCard request={request} errors={errors} onErased={() => { void loadOverview(); void loadMessages(); void loadRules(); }} />
  </Page>;
}

function SettingsCard({ overview, request, onSaved }: { overview: Overview; request: Request; onSaved: () => Promise<void> }) {
  const { enabled, retention_days, daily_messages } = overview.settings;
  const [form, setForm] = useState<Settings>({ enabled, retention_days, daily_messages });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const now = Date.now();
  async function save() {
    setBusy(true);
    setError("");
    try {
      await request("/house/settings", form, "PUT");
      await onSaved();
    } catch (failure) {
      setError(problemOf(failure));
    } finally {
      setBusy(false);
    }
  }
  return <Card title="Listening to the house"
    description="Pick the entities in Home Assistant, under the Biflok integration's options. Only those are sent.">
    <div className="house-settings">
      <Toggle label="Take house events" checked={form.enabled} onChange={value => setForm({ ...form, enabled: value })}
        hint="Off: Home Assistant sends nothing and no rule fires." />
      <NumberField label="Keep history (days)" value={form.retention_days} min={7} max={180}
        onChange={value => setForm({ ...form, retention_days: value ?? 60 })} />
      <NumberField label="Messages a day at most" value={form.daily_messages} min={0} max={50}
        onChange={value => setForm({ ...form, daily_messages: value ?? 5 })} hint="For all house rules of one person together." />
    </div>
    <Button variant="primary" busy={busy} onClick={() => void save()}>Save</Button>
    <div aria-live="polite">{error && <StatusMessage tone="error">{error}</StatusMessage>}</div>
    <dl className="facts">
      <div><dt>Home Assistant</dt><dd>{overview.last_contact_at ? `Last heard ${relativeTime(overview.last_contact_at, now)}` : "Not heard from yet"}</dd></div>
      <div><dt>History</dt><dd>{overview.events} changes of {overview.entities} entities, {(overview.bytes / 1_048_576).toFixed(1)} MB</dd></div>
      {overview.delay_p95_seconds !== null &&
        <div><dt>Delay</dt><dd>95% arrive within {overview.delay_p95_seconds < 60 ? `${Math.max(0, overview.delay_p95_seconds).toFixed(1)} s` : duration(overview.delay_p95_seconds)}</dd></div>}
      {overview.dropped > 0 && <div><dt>Lost</dt><dd>{overview.dropped} changes while Biflok was away</dd></div>}
    </dl>
  </Card>;
}

function RulesCard({ rules, request, onChanged }: { rules: Rule[] | null; request: Request; onChanged: () => Promise<void> }) {
  const [tests, setTests] = useState<Record<number, Tested>>({});
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState("");
  const now = Date.now();
  async function act(key: string, action: () => Promise<unknown>) {
    setBusy(key);
    setError("");
    try { await action(); } catch (failure) { setError(problemOf(failure)); } finally { setBusy(null); }
  }
  return <Card title="Rules" description="A rule only records what it would have done until you switch it on. Changing what starts it switches it off again."
    actions={<Link to="/hive/automations/new">New automation</Link>}>
    <div aria-live="polite">{error && <StatusMessage tone="error">{error}</StatusMessage>}</div>
    {rules === null ? <p className="quiet" role="status">Loading…</p>
      : rules.length === 0 ? <EmptyState title="No house rules yet">
        Make an automation and choose “When something happens in the house”.</EmptyState>
        : <ul className="house-list">{rules.map(rule => {
          const problem = ruleProblem(rule);
          const tested = tests[rule.id];
          return <li key={rule.id}>
            <div className="house-row">
              <Link to={`/hive/automations/${rule.id}`}>{rule.title}</Link>
              <Badge tone={rule.live && !problem ? "ok" : "muted"}>{problem ? "Not used" : rule.live ? "On" : "Only recording"}</Badge>
              <span className="house-actions">
                <Button busy={busy === `test-${rule.id}`} aria-label={`Test ${rule.title} on the last 7 days`}
                  onClick={() => void act(`test-${rule.id}`, async () => {
                    const result = await request<Tested>("/house/rules/test?days=7", rule.trigger);
                    setTests(current => ({ ...current, [rule.id]: result }));
                  })}>Test on 7 days</Button>
                <Button variant={rule.live ? "secondary" : "primary"} busy={busy === `live-${rule.id}`}
                  aria-label={`${rule.live ? "Switch off" : "Switch on"} ${rule.title}`}
                  onClick={() => void act(`live-${rule.id}`, async () => {
                    await request(`/house/rules/${rule.id}/live`, { live: !rule.live }, "PUT");
                    await onChanged();
                  })}>{rule.live ? "Switch off" : "Switch on"}</Button>
              </span>
            </div>
            <p className="quiet">{houseWords(rule.trigger)}{rule.last_fired_at && ` · last ${relativeTime(rule.last_fired_at, now)}`}</p>
            {problem && <StatusMessage tone="warn">{problem}</StatusMessage>}
            {rule.changed_since_live && <StatusMessage tone="warn">It changed after it was switched on, so it only records.</StatusMessage>}
            {!rule.live && rule.updated_by === "unhelpful" &&
              <StatusMessage tone="info">Switched off after three messages in a row were not helpful.</StatusMessage>}
            {tested && <div aria-live="polite">
              <p>{tested.events === 0 ? "No history for this entity in the last 7 days."
                : `Would have fired ${tested.count} ${tested.count === 1 ? "time" : "times"} in 7 days.`}</p>
              {tested.firings.length > 0 && <ul>{tested.firings.slice(-5).reverse().map(item =>
                <li key={item.at}>{date.format(new Date(item.at))}{item.message && `: ${item.message}`}</li>)}</ul>}
            </div>}
          </li>;
        })}</ul>}
  </Card>;
}

function MessagesCard({ messages, request, onChanged }: { messages: Message[] | null; request: Request; onChanged: () => Promise<void> }) {
  const [error, setError] = useState("");
  async function judge(id: number, helpful: boolean) {
    setError("");
    try {
      await request(`/house/messages/${id}/helpful`, { helpful }, "PUT");
      await onChanged();
    } catch (failure) { setError(problemOf(failure)); }
  }
  return <Card title="What the rules did" description="Your answers count: three times “Not helpful” in a row switches a rule off.">
    <div aria-live="polite">{error && <StatusMessage tone="error">{error}</StatusMessage>}</div>
    {messages === null ? <p className="quiet" role="status">Loading…</p>
      : messages.length === 0 ? <p className="quiet">No rule has fired yet.</p>
        : <ul className="house-list">{messages.map(item => {
          const outcome = OUTCOME_WORDS[item.outcome] ?? { text: item.outcome, tone: "muted" as const };
          const said = item.message ?? `${item.entity_id} was ${item.state}`;
          return <li key={item.id}>
            <div className="house-row">
              <span>{said}</span>
              <Badge tone={outcome.tone}>{outcome.text}</Badge>
              <span className="house-actions">
                <Button aria-pressed={item.helpful === true} aria-label={`Helpful: ${said}`} onClick={() => void judge(item.id, true)}>Helpful</Button>
                <Button aria-pressed={item.helpful === false} aria-label={`Not helpful: ${said}`} onClick={() => void judge(item.id, false)}>Not helpful</Button>
              </span>
            </div>
            <p className="quiet">{item.title} · {date.format(new Date(item.fired_at))}{item.held_seconds > 0 && ` · after ${duration(item.held_seconds)}`}</p>
          </li>;
        })}</ul>}
  </Card>;
}

const ANSWERS = [["agree", "That's right"], ["not_now", "Not now"], ["never", "Never"]] as const;

function PatternsCard({ request, errors }: PageProps) {
  const [found, load] = useLoaded<{ patterns: Pattern[]; days_needed: number }>(request, errors, "/house/patterns");
  const [busy, setBusy] = useState(false);
  async function refresh() {
    setBusy(true);
    try {
      await request("/house/patterns/refresh", {}, "POST");
      await load();
    } catch (failure) { errors(failure); } finally { setBusy(false); }
  }
  const answer = (id: number, value: string) =>
    request(`/house/patterns/${id}/answer`, { answer: value }, "PUT").then(load).catch(errors);
  return <Card title="Routines" actions={<Button busy={busy} onClick={() => void refresh()}>Look again</Button>}
    description="Found by counting, every night. Nothing acts on them; your answers show whether the finder is any good.">
    {found === null ? <p className="quiet" role="status">Loading…</p>
      : found.patterns.length === 0 ? <p className="quiet">None yet. It needs at least eight days of history, and works best with {found.days_needed}.</p>
        : <ul className="house-list">{found.patterns.map(item => <li key={item.id}>
          <div className="house-row">
            <span>{item.sentence}</span>
            <span className="quiet">{item.hits} of {item.chances} {item.kind === "time" ? "days" : "times"}</span>
            <span className="house-actions">{ANSWERS.map(([value, label]) =>
              <Button key={value} aria-pressed={item.answer === value} aria-label={`${label}: ${item.sentence}`}
                onClick={() => void answer(item.id, value)}>{label}</Button>)}</span>
          </div>
        </li>)}</ul>}
  </Card>;
}

function TimelineCard({ request, errors, onErased }: PageProps & { onErased: () => void }) {
  const [entity, setEntity] = useState("");
  const [cause, setCause] = useState("");
  const [page, setPage] = useState<Timeline | null>(null);
  const [entities, loadEntities] = useLoaded<{ entities: { entity_id: string; state: string }[] }>(request, errors, "/house/entities");
  async function load(before?: number) {
    const parts = new URLSearchParams();
    if (entity) parts.set("entity_id", entity);
    if (cause) parts.set("cause", cause);
    if (before) parts.set("before", String(before));
    try {
      const next = await request<Timeline>(`/house/events?${parts}`);
      setPage(current => before && current ? { ...next, events: [...current.events, ...next.events] } : next);
    } catch (failure) { errors(failure); }
  }
  useEffect(() => { void load(); }, [request, entity, cause]);
  async function erase() {
    try {
      await request(`/house/events${entity ? `?entity_id=${encodeURIComponent(entity)}` : ""}`, undefined, "DELETE");
      setEntity("");
      await Promise.all([load(), loadEntities()]);
      onErased();
    } catch (failure) { errors(failure); }
  }
  return <Card title="Timeline">
    <div className="automation-filters" role="group" aria-label="Filter the timeline">
      <label className="field inline grow"><span className="field-label">Entity</span>
        <select value={entity} onChange={event => setEntity(event.target.value)}>
          <option value="">All of them</option>
          {entities?.entities.map(item => <option key={item.entity_id} value={item.entity_id}>{item.entity_id} ({item.state})</option>)}
        </select></label>
      <label className="field inline"><span className="field-label">Caused by</span>
        <select value={cause} onChange={event => setCause(event.target.value)}>
          <option value="">Anything</option>
          {Object.entries(CAUSE_WORDS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select></label>
      <ConfirmButton onConfirm={() => void erase()} confirmLabel={entity ? `Erase ${entity} for good` : "Erase all history for good"}>
        {entity ? "Erase this entity's history" : "Erase all history"}</ConfirmButton>
    </div>
    {page === null ? <p className="quiet" role="status">Loading…</p>
      : page.events.length === 0 ? <p className="quiet">Nothing here.</p>
        : <ul className="house-list">{page.events.map(item => <li key={item.id} className="house-row">
          <time className="quiet" dateTime={item.at}>{date.format(new Date(item.at))}</time>
          <span><code>{item.entity_id}</code> {item.old_state} → <strong>{item.new_state}</strong></span>
          <span className="quiet">by {CAUSE_WORDS[item.cause] ?? item.cause}</span>
        </li>)}</ul>}
    {page?.next && <Button onClick={() => void load(page.next!)}>Older changes</Button>}
  </Card>;
}
