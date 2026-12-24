// Speakers & household alerts: which person is reached when a household event fires.
import { api } from "../lib/api";
import type { NotificationSettings } from "../lib/types";
import { Button, Card, SaveBar, SelectField, StatusMessage, TextField, Toggle, useAction,
  useSettingsForm } from "../ui";
import { Link } from "../lib/router";
import { LoadPanel, useLoaded } from "./loaded";

/** What the settings search matches, beyond the section title. */
export const keywords = ["reminders", "notify service", "text-to-speech", "speakers", "alerts",
  "targets", "all speakers", "household alerts", "owner"];

type NotifyTargetRow = { key: number; owner: string; service: string };

let notifyTargetKey = 0;

const notifyTargetRow = (owner = "", service = ""): NotifyTargetRow => ({ key: ++notifyTargetKey, owner, service });

type PersonRow = { key: string; display_name: string };

type AlertsDraft = {
  saved: NotificationSettings;
  enabled: boolean;
  allSpeakers: boolean;
  confirmSpoken: boolean;
  excludedSpeakers: string;
  ttsEntity: string;
  rows: NotifyTargetRow[];
};

type Overview = { notifications: NotificationSettings };

function draftFrom(saved: NotificationSettings): AlertsDraft {
  return {
    saved,
    enabled: saved.enabled,
    allSpeakers: saved.all_speakers,
    confirmSpoken: saved.confirm_spoken,
    excludedSpeakers: (saved.excluded_speakers ?? []).join("\n"),
    ttsEntity: saved.tts_entity ?? "",
    rows: Object.entries(saved.targets).map(([owner, service]) => notifyTargetRow(owner, service)),
  };
}

export function AlertsSettings() {
  const overview = useLoaded(async () => await api<Overview>("/settings"));
  const people = useLoaded(async () => await api<PersonRow[]>("/people"));
  if (overview.problem || !overview.value) {
    return <LoadPanel title="Speakers & household alerts" problem={overview.problem} onRetry={overview.reload}
      description="Which person is reached when a household event fires." />;
  }
  return <AlertsCard settings={overview.value.notifications} people={people.value ?? []} />;
}

function AlertsCard({ settings, people }: { settings: NotificationSettings; people: PersonRow[] }) {
  const services = useAction(async () => (await api<{ services: string[] }>(
    "/settings/home-assistant/notify-services")).services);
  const form = useSettingsForm<AlertsDraft>({
    load: async () => draftFrom((await api<Overview>("/settings")).notifications),
    save: async draft => {
      const targets: Record<string, string> = {};
      for (const row of draft.rows) {
        const owner = row.owner.trim();
        const service = row.service.trim();
        if (!owner && !service) continue;
        if (!owner) throw new Error("Every row needs a person.");
        if (!service) throw new Error(`Choose a notify service for ${nameOf(owner, people)}.`);
        if (targets[owner]) throw new Error(`${nameOf(owner, people)} has more than one row. Remove the duplicate.`);
        targets[owner] = service;
      }
      return draftFrom(await api<NotificationSettings>("/settings/notifications", {
        enabled: draft.enabled, targets, tts_entity: draft.ttsEntity.trim() || null,
        all_speakers: draft.allSpeakers, confirm_spoken: draft.confirmSpoken,
        excluded_speakers: draft.excludedSpeakers.split(/[\s,]+/).filter(Boolean),
      }, "PUT"));
    },
    initial: draftFrom(settings),
    leaveMessage: "You have unsaved household alert settings. Leave them?",
  });
  const draft = form.draft;

  // A stored owner that matches a person key is that person; anything else keeps its own words.
  const known = new Map(people.map(person => [person.key, person.display_name]));
  const stored = [...new Set([...draft.rows.map(row => row.owner), ...Object.keys(draft.saved.targets)])]
    .filter(owner => owner && !known.has(owner));
  const options = [{ value: "", label: "Choose a person" },
    ...people.map(person => ({ value: person.key, label: person.display_name })),
    ...stored.map(owner => ({ value: owner, label: owner }))];
  const free = people.filter(person => !draft.rows.some(row => row.owner === person.key));

  const edit = (key: number, patch: Partial<NotifyTargetRow>) =>
    form.set(current => ({ ...current, rows: current.rows.map(row => row.key === key ? { ...row, ...patch } : row) }));
  const serviceOptions = [...new Set([...(services.result ?? []), ...draft.rows.map(row => row.service)])].filter(Boolean);

  return <Card title="Speakers & household alerts" appliesTo="Whole household"
    description="Which person is reached when a household event fires, and which Home Assistant service says it.">
    <form onSubmit={event => { event.preventDefault(); void form.save(); }}>
      <Toggle label="Deliver due reminders to Home Assistant" checked={draft.enabled}
        onChange={enabled => form.set({ enabled })}
        hint="Off, a reminder only appears in Monitoring › Delivery queue." />
      <Toggle label="Ask for confirmation on the original speaker" checked={draft.confirmSpoken}
        onChange={confirmSpoken => form.set({ confirmSpoken })}
        hint="The satellite listens for a reply. Without confirmation, Biflok tries the person's other channels." />
      <Toggle label="Play alerts without a confirmation prompt on every speaker" checked={draft.allSpeakers}
        onChange={allSpeakers => form.set({ allSpeakers })}
        hint="Controls legacy announcements. Confirmed delivery starts on the speaker that took the request." />
      <label className="field">
        <span>Exclude from all-speaker notifications</span>
        <textarea value={draft.excludedSpeakers} rows={3}
          placeholder="assist_satellite.kids_room"
          onChange={event => form.set({ excludedSpeakers: event.target.value })} />
        <small className="field-hint">Enter Assist satellite entity IDs, one per line.</small>
      </label>
      <h3 className="subheading">People &amp; services</h3>
      {draft.rows.length ? <div className="table-wrap">
        <table className="target-table">
          <thead><tr>
            <th scope="col">Person</th>
            <th scope="col">Notify service</th>
            <th scope="col" className="target-action">Remove</th>
          </tr></thead>
          <tbody>
            {draft.rows.map((row, index) => <tr key={row.key}>
              <td data-label="Person">
                <SelectField label={<span className="visually-hidden">{`Person ${index + 1}`}</span>}
                  value={row.owner} options={options} onChange={owner => edit(row.key, { owner })} />
              </td>
              <td data-label="Notify service">
                <TextField label={<span className="visually-hidden">{`Notify service ${index + 1}`}</span>}
                  value={row.service} list="notify-services" maxLength={255} placeholder="notify.mobile_app_phone"
                  onChange={service => edit(row.key, { service })} />
              </td>
              <td>
                <Button variant="secondary" aria-label={`Remove the row for ${nameOf(row.owner, people)}`}
                  onClick={() => form.set(current => ({
                    ...current, rows: current.rows.filter(other => other.key !== row.key),
                  }))}>Remove</Button>
              </td>
            </tr>)}
          </tbody>
        </table>
      </div> : <p className="helper">
        Nobody is listed, so a reminder only appears in Monitoring › Delivery queue.
      </p>}
      <datalist id="notify-services">
        {serviceOptions.map(service => <option key={service} value={service} />)}
      </datalist>
      <div className="button-line">
        <Button variant="secondary" onClick={() => form.set(current => ({
          ...current, rows: [...current.rows, notifyTargetRow(free[0]?.key ?? "")],
        }))}>Add a person</Button>
        <Button variant="secondary" busy={services.busy} onClick={() => void services.run()}>
          {services.result ? "Reload the service list" : "Load the services"}
        </Button>
      </div>
      {services.error && <StatusMessage tone="error">{services.error}</StatusMessage>}
      <TextField label="Text-to-speech entity" value={draft.ttsEntity} maxLength={255} placeholder="tts.piper"
        onChange={ttsEntity => form.set({ ttsEntity })}
        hint="A speaker channel whose target is a media player speaks through this entity." />
      <p className="helper">
        A notify service is a Home Assistant service such as <code>notify.mobile_app_phone</code>. A person's own
        phone and speaker channels live with them under{" "}
        <Link to="/people">People</Link>.
      </p>
      <SaveBar saving={form.saving} dirty={form.dirty} onSave={() => void form.save()} onDiscard={form.discard}
        status={form.status} error={form.error} at={draft.saved.updated_at} by={draft.saved.updated_by} />
    </form>
  </Card>;
}

function nameOf(owner: string, people: PersonRow[]) {
  return people.find(person => person.key === owner)?.display_name ?? owner ?? "this person";
}
