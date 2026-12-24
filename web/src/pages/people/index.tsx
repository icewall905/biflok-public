// People › Everyone: the household list, adding a person and importing the old profile keys.
import { useEffect, useState } from "react";
import type { PageProps, Request } from "../../lib/api";
import { Link } from "../../lib/router";
import { Badge, Button, Card, EmptyState, Field, Page, SaveBar, SelectField, StatusMessage, Tabs,
  TextField, Toggle, useAction, useSettingsForm } from "../../ui";
import { identityKinds } from "./identities";

export type Person = {
  key: string;
  display_name: string;
  kind: "adult" | "child" | "guest";
  birthday: string | null;
  language: string | null;
  timezone: string;
  gender: "female" | "male" | "nonbinary" | null;
  enabled: boolean;
  updated_at: string;
  memory_count?: number;
  age?: number | null;
  pending_count?: number;
  identity_kinds?: string[];
  last_seen_satellite?: string | null;
};

export const peopleTabs = [
  { id: "people", label: "Everyone", to: "/people" },
  { id: "people.voices", label: "Unrecognized voices", to: "/people/voices" },
  { id: "people.voiceid", label: "Voice ID", to: "/people/voice-id" },
] as const;

export const personKinds = [
  { value: "adult", label: "Adult" },
  { value: "child", label: "Child" },
  { value: "guest", label: "Guest" },
] as const;

const genders = [
  { value: "", label: "Not set" },
  { value: "female", label: "Female" },
  { value: "male", label: "Male" },
  { value: "nonbinary", label: "Non-binary" },
];

const keyPattern = /^[a-z0-9][a-z0-9_-]{0,63}$/;
const kindLabel = (kind: string) => personKinds.find(item => item.value === kind)?.label ?? kind;

type Draft = {
  key: string;
  display_name: string;
  kind: Person["kind"];
  birthday: string;
  language: string;
  timezone: string;
  gender: string;
  enabled: boolean;
};

function blankDraft(): Draft {
  return {
    key: "", display_name: "", kind: "guest", birthday: "", language: "",
    timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC", gender: "", enabled: true,
  };
}

function identityLine(person: Person): string {
  const kinds = (person.identity_kinds ?? [])
    .map(kind => identityKinds.find(([value]) => value === kind)?.[1])
    .filter(Boolean);
  return kinds.length ? kinds.join(" · ") : "No identity yet";
}

export function PeoplePage({ request, errors }: PageProps) {
  const [people, setPeople] = useState<Person[]>();
  const [adding, setAdding] = useState(false);
  const [notice, setNotice] = useState("");
  const [problem, setProblem] = useState("");

  function refresh() {
    return request<Person[]>("/people").then(setPeople);
  }

  useEffect(() => {
    void refresh().catch(error => {
      setPeople([]);
      errors(error);
    });
  }, [request]);

  const importer = useAction(() => request<{ eligible_profiles: number }>("/people/import", {}), { errors });

  function report(error: unknown) {
    setProblem((error as Error).message);
  }

  function imported() {
    void importer.run().then(result => {
      if (!result) return;
      setNotice(result.eligible_profiles
        ? `Imported ${result.eligible_profiles} ${result.eligible_profiles === 1 ? "person" : "people"}.`
        : "Every key heard so far already belongs to a person.");
      void refresh().catch(report);
    });
  }

  function created(name: string) {
    setAdding(false);
    setNotice(`${name} is on the list. Open the person to link a voice or a device.`);
    void refresh().catch(report);
  }

  return <Page title="People" actions={<>
    <Button variant="primary" onClick={() => setAdding(true)}>Add person</Button>
    <Button busy={importer.busy} onClick={imported}>Import existing people</Button>
  </>}>
    <Tabs tabs={peopleTabs} active="people" />
    {notice && <StatusMessage tone="ok">{notice}</StatusMessage>}
    {problem && <StatusMessage tone="error">{problem}</StatusMessage>}
    {importer.error && <StatusMessage tone="error">{importer.error}</StatusMessage>}
    {adding && <AddPerson request={request} errors={errors} onCreated={created} onCancel={() => setAdding(false)} />}
    {people === undefined
      ? <StatusMessage tone="info">Loading the household…</StatusMessage>
      : people.length
        ? <ul className="people-cards">{people.map(person => <li key={person.key}>
          <PersonCard person={person} />
        </li>)}</ul>
        : <EmptyState title="No people yet"
          actions={<Button variant="primary" onClick={() => setAdding(true)}>Add person</Button>}>
          Add a person to link their voice, their devices and what Biflok remembers about them.
        </EmptyState>}
  </Page>;
}

function PersonCard({ person }: { person: Person }) {
  const memories = person.memory_count ?? 0;
  return <Card as="article" title={person.display_name}
    description={`${kindLabel(person.kind)}${person.age != null ? ` · ${person.age} years` : ""} · ${memories} ${memories === 1 ? "memory" : "memories"}`}
    actions={<>
      {!!person.pending_count && <Badge tone="warn">{`${person.pending_count} to review`}</Badge>}
      {person.enabled ? <Badge tone="ok">On</Badge> : <Badge tone="warn">Off</Badge>}
    </>}>
    <p className="helper">{identityLine(person)}</p>
    {person.last_seen_satellite && <p className="helper">Last heard on {person.last_seen_satellite}.</p>}
    <div className="button-line">
      <Link className="secondary" to={`/people/${person.key}/profile`}>Open person</Link>
    </div>
  </Card>;
}

function AddPerson({ request, errors, onCreated, onCancel }: {
  request: Request;
  errors: (error: unknown) => void;
  onCreated: (name: string) => void;
  onCancel: () => void;
}) {
  const [problem, setProblem] = useState("");
  const form = useSettingsForm<Draft>({
    initial: blankDraft(),
    load: async () => blankDraft(),
    errors,
    leaveMessage: "This person is not saved. Leave without adding them?",
    save: async draft => {
      await request<Person>("/people", {
        key: draft.key.trim(),
        display_name: draft.display_name.trim(),
        kind: draft.kind,
        birthday: draft.birthday || null,
        language: draft.language.trim() || null,
        timezone: draft.timezone.trim(),
        gender: draft.gender || null,
        enabled: draft.enabled,
      });
    },
  });

  function submit() {
    if (!keyPattern.test(form.draft.key.trim())) {
      setProblem("A person key is up to 64 lowercase letters, digits, dashes or underscores.");
      return;
    }
    if (!form.draft.display_name.trim()) {
      setProblem("Give the person a name.");
      return;
    }
    if (!form.draft.timezone.trim()) {
      setProblem("Give the person a timezone, so their times read right.");
      return;
    }
    setProblem("");
    const name = form.draft.display_name.trim();
    void form.save().then(saved => { if (saved) onCreated(name); });
  }

  const set = form.set;
  return <Card title="Add a person" appliesTo="Whole household"
    description="A person is the household's record of someone: who they are to Biflok, and what it may recall about them."
    actions={<Button variant="link" onClick={onCancel}>Cancel</Button>}>
    <TextField label="Profile key" value={form.draft.key} maxLength={64} pattern="[a-z0-9][a-z0-9_-]{0,63}"
      hint="Lowercase letters, digits, dashes or underscores. It cannot change later."
      onChange={key => set({ key: key.toLowerCase() })} />
    <TextField label="Name" value={form.draft.display_name} maxLength={128}
      onChange={display_name => set({ display_name })} />
    <SelectField label="Kind" value={form.draft.kind} options={personKinds}
      hint="A child is answered within the household's limits for children. A guest gets their own memories and reminders."
      onChange={kind => set({ kind: kind as Person["kind"] })} />
    <Field label="Birthday">
      <input type="date" value={form.draft.birthday}
        onChange={event => set({ birthday: event.target.value })} />
    </Field>
    <TextField label="Language" value={form.draft.language} maxLength={35}
      hint="Leave blank to answer in the language it was asked in."
      onChange={language => set({ language })} />
    <TextField label="Timezone" value={form.draft.timezone} maxLength={128}
      hint="Such as Europe/Copenhagen. What “tomorrow” means for them."
      onChange={timezone => set({ timezone })} />
    <SelectField label="Gender" value={form.draft.gender} options={genders}
      onChange={gender => set({ gender })} />
    <Toggle label="On" checked={form.draft.enabled}
      hint="An off person is kept, with everything about them, but is not answered."
      onChange={enabled => set({ enabled })} />
    {problem && <StatusMessage tone="error">{problem}</StatusMessage>}
    <SaveBar saving={form.saving} dirty={form.dirty} onSave={submit} onDiscard={form.discard}
      status={form.status} error={form.error} saveLabel="Add person" />
  </Card>;
}
