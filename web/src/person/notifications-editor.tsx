// P05b: the one place where a person's deliveries are set up — the default way to reach them,
// then the channels themselves. Only an administrator may point someone at a phone or a
// speaker, so the Home Assistant target list is theirs alone (people_api.py, put_channels).
// Callers key this component by person, because a scope change is a different person.
import { useRef, useState } from "react";
import { APIError } from "../lib/api";
import { Button, Card, Checkbox, Field, NumberField, SaveBar, SelectField, StatusMessage, TestResult,
  TextField, useAction, useSettingsForm } from "../ui";
import { appliesTo, isAdmin, personPath, type PersonPanelProps } from "./scope";

export type ChannelKind = "ha_notify" | "matrix" | "speaker_area" | "ntfy" | "gotify" | "desktop";
export type Channel = {
  kind: ChannelKind;
  target: string;
  priority: number;
  enabled: boolean;
  quiet_hours: { start: string; end: string } | null;
  presence_entity: string | null;
};

type ChannelsResponse = { updated_at: string; channels: Channel[]; notify_enabled?: boolean };
type PreferencesResponse = { updated_at: string; preferences: { key: string; value: unknown }[] };
type Route = {
  kind: ChannelKind | "console";
  target: string;
  source: "default" | "priority" | "legacy";
  label: string;
  quiet: boolean;
  usable: boolean;
  reason: string | null;
};
type DeliveryPlan = { notify_enabled: boolean; routes: Route[]; notes: string[] };

// A reach plan: for each kind of message, the steps to try in order (server/biflok/reach.py).
export type ReachChannel = "here" | "speakers" | "phone" | "matrix" | "ntfy" | "gotify" | "desktop" | "console";
export type ReachStep = { channel: ReachChannel; wait_minutes: number };
export type ReachRules = Partial<Record<string, { steps: ReachStep[] }>>;
type ReachResponse = {
  updated_at: string;
  rules: ReachRules;
  purposes: { key: string; label: string; answerable: boolean }[];
  channels: { key: ReachChannel; label: string }[];
  suggested: ReachRules;
};

type Draft = { channel: string; channels: Channel[]; allSpeakerFallback: boolean; reach: ReachRules };

const blank: Draft = { channel: "", channels: [], allSpeakerFallback: false, reach: {} };
const maxSteps = 6;

// Which saved channel row a step needs; the rest are always there (or depend on the house).
const reachNeeds: Partial<Record<ReachChannel, ChannelKind>> = {
  phone: "ha_notify", matrix: "matrix", ntfy: "ntfy", gotify: "gotify", desktop: "desktop",
};

/** Say a rule the way a person reads it; mirrors reach.describe on the server. */
export function describeRule(steps: ReachStep[], answerable: boolean,
  labels: Record<string, string>): string {
  return steps.map((step, place) => {
    const label = labels[step.channel] ?? step.channel;
    if (place === 0) return `First ${label}`;
    const wait = steps[place - 1].wait_minutes;
    if (!answerable) return `if that cannot be delivered: ${label}`;
    if (!wait) return `no answer: ${label} straight away`;
    return `no answer after ${wait === 1 ? "1 minute" : `${wait} minutes`}: ${label}`;
  }).join("; ") + ".";
}

function ReachRuleEditor({ purpose, answerable, steps, channels, labels, saved, disabled, onChange }: {
  purpose: string;
  answerable: boolean;
  steps: ReachStep[] | undefined;
  channels: { key: ReachChannel; label: string }[];
  labels: Record<string, string>;
  saved: Channel[];
  disabled: boolean;
  onChange: (steps: ReachStep[] | undefined) => void;
}) {
  const custom = steps !== undefined;
  const setStep = (place: number, patch: Partial<ReachStep>) =>
    onChange((steps ?? []).map((step, index) => index === place ? { ...step, ...patch } : step));
  const move = (place: number, by: number) => {
    const next = [...(steps ?? [])];
    [next[place], next[place + by]] = [next[place + by], next[place]];
    onChange(next);
  };
  const unused = channels.filter(choice => !(steps ?? []).some(step => step.channel === choice.key));
  return <fieldset className="reach-rule">
    <legend>{purpose}</legend>
    <SelectField label="How to reach me" value={custom ? "custom" : ""} disabled={disabled}
      options={[{ value: "", label: "My default order (below)" }, { value: "custom", label: "These steps, in order" }]}
      onChange={value => onChange(value ? [{ channel: answerable ? "here" : "matrix", wait_minutes: answerable ? 2 : 0 }]
        : undefined)} />
    {custom && <ol className="reach-steps">
      {steps.map((step, place) => {
        const need = reachNeeds[step.channel];
        const missing = need !== undefined && !saved.some(row => row.kind === need && row.enabled);
        const last = place === steps.length - 1;
        return <li key={place}>
          <div className="reach-step">
            <SelectField label={place === 0 ? "First" : answerable ? "Then" : "Otherwise"} value={step.channel}
              disabled={disabled}
              options={channels.filter(choice => choice.key === step.channel || unused.includes(choice))
                .map(choice => ({ value: choice.key, label: choice.label }))}
              onChange={channel => setStep(place, { channel: channel as ReachChannel })} />
            {answerable && !last && <NumberField label="Wait for an answer (minutes)" value={step.wait_minutes}
              min={0} max={240} disabled={disabled}
              onChange={wait => setStep(place, { wait_minutes: Math.max(0, Math.min(240, wait ?? 0)) })} />}
            <div className="button-line">
              <Button variant="secondary" disabled={disabled || place === 0} aria-label={`Move step ${place + 1} up`}
                onClick={() => move(place, -1)}>↑</Button>
              <Button variant="secondary" disabled={disabled || last} aria-label={`Move step ${place + 1} down`}
                onClick={() => move(place, 1)}>↓</Button>
              <Button variant="secondary" disabled={disabled || steps.length === 1}
                onClick={() => onChange(steps.filter((_, index) => index !== place))}>Remove</Button>
            </div>
          </div>
          {missing && <p className="field-hint">No enabled {labels[step.channel]} channel is set up below,
            so this step is skipped.</p>}
        </li>;
      })}
    </ol>}
    {custom && <div className="button-line">
      <Button variant="secondary" disabled={disabled || steps.length >= maxSteps || !unused.length}
        onClick={() => onChange([...steps, { channel: unused[0].key, wait_minutes: 0 }])}>Add a step</Button>
    </div>}
    {custom && steps.length > 0 && <p className="helper reach-summary">{describeRule(steps, answerable, labels)}</p>}
  </fieldset>;
}

const kindLabels: readonly (readonly [ChannelKind, string])[] = [
  ["ha_notify", "Home Assistant notify"],
  ["matrix", "Matrix"],
  ["speaker_area", "Speaker area"],
  ["ntfy", "Ntfy"],
  ["gotify", "Gotify"],
  ["desktop", "Desktop Bee"],
];

const targetHints: Record<ChannelKind, string> = {
  ha_notify: "The notify service name, without the notify prefix.",
  matrix: "A room ID or alias to post to using your Matrix account, or your Matrix user ID for a direct message from the bot.",
  speaker_area: "A media player, an assist satellite, or an area id to announce to.",
  ntfy: "The topic to publish to; the Ntfy account supplies the server and any token.",
  gotify: "A name for this destination; the Gotify account supplies the server and app token.",
  desktop: "A name for this destination, such as computer. Desktop Bee shows the notification while it is running and signed in as you; otherwise the next channel is tried.",
};

const deliveryChoices: readonly (readonly [string, string])[] = [
  ["", "My channels, in priority order"],
  ["matrix", "A Matrix direct message from the bot"],
  ["phone", "A phone notification from Home Assistant"],
  ["speaker", "A speaker in Home Assistant"],
  ["desktop", "Desktop Bee on my computer"],
  ["console", "Only this console"],
];

const same = (left: unknown, right: unknown) => JSON.stringify(left) === JSON.stringify(right);
const newChannel = (priority: number): Channel => ({ kind: "ha_notify", target: "", priority,
  enabled: true, quiet_hours: null, presence_entity: null });

function ChannelRow({ position, channel, disabled, notifyEnabled, services, servicesId, testPath, request,
  onChange, onRemove }: {
  position: number;
  channel: Channel;
  disabled: boolean;
  notifyEnabled: boolean;
  services: readonly string[];
  servicesId: string;
  testPath: string;
  request: PersonPanelProps["request"];
  onChange: (patch: Partial<Channel>) => void;
  onRemove: () => void;
}) {
  const test = useAction(() => request(testPath, { kind: channel.kind, target: channel.target }));
  const quiet = channel.quiet_hours;
  return <fieldset>
    <legend>Channel {position + 1}</legend>
    <SelectField label="Type" value={channel.kind} disabled={disabled}
      options={kindLabels.map(([value, label]) => ({ value, label }))}
      onChange={kind => onChange({ kind: kind as ChannelKind })} />
    <TextField label="Target" value={channel.target} required disabled={disabled} maxLength={128}
      hint={targetHints[channel.kind]}
      list={channel.kind === "ha_notify" && services.length ? servicesId : undefined}
      onChange={target => onChange({ target })} />
    <NumberField label="Priority" value={channel.priority} min={0} max={1000} disabled={disabled}
      hint="Lower numbers are tried first." onChange={priority => onChange({ priority: priority ?? 0 })} />
    <Checkbox label="Enabled" checked={channel.enabled} disabled={disabled}
      onChange={enabled => onChange({ enabled })} />
    <Checkbox label="Quiet hours" checked={quiet !== null} disabled={disabled}
      onChange={on => onChange({ quiet_hours: on ? { start: "22:00", end: "07:00" } : null })} />
    {quiet && <div className="button-line">
      <Field label="Quiet from">
        <input type="time" value={quiet.start} disabled={disabled}
          onChange={event => onChange({ quiet_hours: { start: event.target.value, end: quiet.end } })} />
      </Field>
      <Field label="Quiet until">
        <input type="time" value={quiet.end} disabled={disabled}
          onChange={event => onChange({ quiet_hours: { start: quiet.start, end: event.target.value } })} />
      </Field>
    </div>}
    {channel.kind === "speaker_area" && <TextField label="Presence entity" maxLength={120}
      value={channel.presence_entity ?? ""} disabled={disabled} placeholder="person.hugo"
      hint="Announce only when this entity is home; otherwise the next channel is tried."
      onChange={value => onChange({ presence_entity: value.trim() || null })} />}
    <div className="button-line">
      <Button variant="secondary" busy={test.busy}
        disabled={disabled || !notifyEnabled || !channel.enabled || !channel.target}
        onClick={() => void test.run()}>Send test</Button>
      <Button variant="secondary" disabled={disabled} onClick={onRemove}>Remove</Button>
    </div>
    {test.error && <StatusMessage tone="error">{test.error}</StatusMessage>}
    {test.result !== undefined && <TestResult result={{ ok: true, message: "Test notification sent." }} />}
  </fieldset>;
}

export function NotificationsEditor({ scope, request, errors, admin }: PersonPanelProps) {
  const channelsPath = personPath(scope, "/channels");
  const preferencesPath = personPath(scope, "/preferences");
  const planPath = personPath(scope, "/channels/plan");
  const reachPath = personPath(scope, "/reach-plan");
  const mayPoint = isAdmin(scope, admin);
  const latest = useRef("");
  const stored = useRef<Draft>(blank);
  const [plan, setPlan] = useState<DeliveryPlan>();
  const [savedAt, setSavedAt] = useState<string>();
  const [ready, setReady] = useState(false);
  const [services, setServices] = useState<string[]>([]);
  const [reachInfo, setReachInfo] = useState<ReachResponse>();

  async function load(): Promise<Draft> {
    const [channels, preferences, current, reachPlan] = await Promise.all([
      request<ChannelsResponse>(channelsPath),
      request<PreferencesResponse>(preferencesPath),
      request<DeliveryPlan>(planPath),
      request<ReachResponse>(reachPath),
    ]);
    setReachInfo(reachPlan);
    latest.current = preferences.updated_at;
    setSavedAt(preferences.updated_at);
    setPlan(current);
    const chosen = preferences.preferences.find(item => item.key === "default_channel")?.value;
    const values = { channel: typeof chosen === "string" ? chosen : "", channels: channels.channels,
      allSpeakerFallback: preferences.preferences.some(item => item.key === "speaker_fallback_all" && item.value === true),
      reach: reachPlan.rules,
    };
    stored.current = values;
    setReady(true);
    return values;
  }

  /** The channels and the default travel together: both check the person's revision. */
  async function persist(next: Draft): Promise<Draft> {
    const channelsChanged = !same(next.channels, stored.current.channels);
    const preferenceChanges = {
      ...(next.channel !== stored.current.channel ? { default_channel: next.channel || null } : {}),
      ...(next.allSpeakerFallback !== stored.current.allSpeakerFallback ?
        { speaker_fallback_all: next.allSpeakerFallback } : {}),
    };
    const reachChanged = !same(next.reach, stored.current.reach);
    if (!channelsChanged && !reachChanged && !Object.keys(preferenceChanges).length) return load();
    let revision = latest.current;
    try {
      if (channelsChanged) {
        const saved = await request<ChannelsResponse>(channelsPath,
          { updated_at: revision, channels: next.channels }, "PUT");
        revision = saved.updated_at;
        stored.current = { ...stored.current, channels: saved.channels };
      }
      if (reachChanged) {
        const saved = await request<ReachResponse>(reachPath,
          { updated_at: revision, rules: next.reach }, "PUT");
        revision = saved.updated_at;
        stored.current = { ...stored.current, reach: saved.rules };
      }
      if (Object.keys(preferenceChanges).length) {
        await request(preferencesPath, { updated_at: revision, values: preferenceChanges }, "PUT");
      }
    } catch (problem) {
      if (!(problem instanceof APIError) || problem.status !== 409) throw problem;
      // Somebody saved this person first: keep what was typed, take the current revision, and
      // let the next Save carry it.
      latest.current = (await request<ChannelsResponse>(channelsPath)).updated_at;
      throw problem;
    }
    return load();
  }

  const form = useSettingsForm<Draft>({ load, save: persist, initial: blank, errors });
  const draft = form.draft;
  const edit = (patch: Partial<Draft>) => form.set(patch);
  const loadServices = useAction(() => request<{ services: string[] }>("/settings/home-assistant/notify-services"));
  const servicesId = "person-notify-services";
  const reachLabels = Object.fromEntries((reachInfo?.channels ?? []).map(item => [item.key, item.label]));
  const setRule = (purpose: string, steps: ReachStep[] | undefined) => {
    const next: ReachRules = { ...draft.reach };
    if (steps === undefined) delete next[purpose];
    else next[purpose] = { steps };
    edit({ reach: next });
  };

  return <form onSubmit={event => { event.preventDefault(); void form.save(); }}>
    {!ready && <Card title="Notifications" appliesTo={appliesTo(scope)}>
      <p className="helper" role="status">Loading where reminders go…</p>
    </Card>}
    {ready && <>
      {reachInfo && <Card title="Who reaches you, for what" appliesTo={appliesTo(scope)} className="people-panel reach-plan"
        description="For each kind of message, where to try first and where to go next. A step that cannot deliver right now (not set up, quiet hours, away, computer off) passes to the next at once.">
        <p className="helper">For timers and reminders, answering stops the next steps: tap Done in the app
          or console, say “got it” to the speaker, or say yes when the speaker asks whether you heard it.</p>
        <div className="button-line">
          <Button variant="secondary" disabled={form.saving}
            onClick={() => edit({ reach: { ...reachInfo.suggested, ...draft.reach } })}>
            Fill in a suggested plan</Button>
        </div>
        {reachInfo.purposes.map(purpose => <ReachRuleEditor key={purpose.key} purpose={purpose.label}
          answerable={purpose.answerable} steps={draft.reach[purpose.key]?.steps} channels={reachInfo.channels}
          labels={reachLabels} saved={draft.channels} disabled={form.saving}
          onChange={steps => setRule(purpose.key, steps)} />)}
      </Card>}
      <Card title="Default way to reach you" appliesTo={appliesTo(scope)}
        description="Where a message goes when it names no channel of its own and no step plan above covers it.">
        <div className="people-fields">
          <SelectField label="Deliver my reminders and notifications to" value={draft.channel}
            disabled={form.saving} options={deliveryChoices.map(([value, label]) => ({ value, label }))}
            hint="A reminder that names its own channel goes there first."
            onChange={channel => edit({ channel })} />
          <Checkbox label="Fallback to all speakers if nobody confirms" checked={draft.allSpeakerFallback}
            disabled={form.saving} onChange={allSpeakerFallback => edit({ allSpeakerFallback })} />
          <p className="field-hint">The alert may be heard in other rooms. Household speaker exclusions still apply.</p>
        </div>
        {plan && !plan.notify_enabled && <StatusMessage tone="warn">
          Delivery is switched off on the server, so nothing sends yet. Your choice is kept.</StatusMessage>}
        {plan && <>
          <p className="helper">In order, as they would be tried now:</p>
          <ul className="delivery-plan">
            {plan.routes.map(route => <li key={`${route.kind}:${route.target}`}>
              {route.label}
              {route.source === "default" && <small> your default</small>}
              {route.usable ? null : <small> — {route.reason ?? "cannot send"}</small>}
              {route.quiet && <small> (quiet hours now)</small>}
            </li>)}
            {!plan.routes.length && <li>No channel is set, so nothing would be delivered.</li>}
          </ul>
          {plan.notes.map(note => <p className="helper" key={note}>{note}</p>)}
        </>}
      </Card>
      <Card title="Notification channels" appliesTo={appliesTo(scope)} className="people-panel notification-channels"
        description="Everywhere Biflok may reach you, in the order it tries them.">
        {!mayPoint && <StatusMessage tone="info">
          Ask an administrator to add a phone or speaker channel. You may change the rest.</StatusMessage>}
        {mayPoint && <div className="button-line">
          <Button variant="secondary" busy={loadServices.busy}
            onClick={() => void loadServices.run().then(result => setServices(result?.services ?? []))}>
            Load Home Assistant targets</Button>
        </div>}
        {mayPoint && <datalist id={servicesId}>
          {services.map(service => <option key={service} value={service} />)}
        </datalist>}
        {loadServices.error && <StatusMessage tone="error">{loadServices.error}</StatusMessage>}
        {!draft.channels.length && <p className="helper">No channel yet, so nothing would reach you.</p>}
        {draft.channels.map((channel, position) => <ChannelRow key={position} position={position} channel={channel}
          disabled={form.saving} notifyEnabled={plan?.notify_enabled ?? false} services={services}
          servicesId={servicesId} testPath={`${channelsPath}/test`} request={request}
          onChange={patch => edit({ channels: draft.channels.map((item, place) =>
            place === position ? { ...item, ...patch } : item) })}
          onRemove={() => edit({ channels: draft.channels.filter((_, place) => place !== position) })} />)}
        <div className="button-line">
          <Button variant="secondary" disabled={form.saving || draft.channels.length >= 25}
            onClick={() => edit({ channels: [...draft.channels, newChannel(draft.channels.length)] })}>
            Add channel</Button>
        </div>
      </Card>
      <SaveBar saving={form.saving} dirty={form.dirty} onSave={() => void form.save()} onDiscard={form.discard}
        status={form.status} error={form.error} at={savedAt} />
    </>}
  </form>;
}
