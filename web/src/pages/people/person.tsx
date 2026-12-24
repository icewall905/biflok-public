// People › person: one household member, with every panel that belongs to them.
import { useEffect, useState } from "react";
import { APIError, type PageProps, type Request } from "../../lib/api";
import { navigate, pathFor, route, useRoute } from "../../lib/router";
import { ActivityList, JobsList, Memories, NotificationsEditor, PreferencesForm, Instructions } from "../../person";
import { Button, Card, Field, Page, SaveBar, SelectField, StatusMessage, Tabs, TextField, Toggle,
  useAction, useSettingsForm } from "../../ui";
import { personKinds, type Person } from "./index";
import { IdentitiesPanel } from "./identities";
import { PermissionsPanel } from "./permissions";
import { dateTime } from "../../lib/locale";

type Draft = {
  display_name: string;
  kind: Person["kind"];
  birthday: string;
  language: string;
  timezone: string;
  gender: string;
  enabled: boolean;
  updated_at: string;
};

const genders = [
  { value: "", label: "Not set" },
  { value: "female", label: "Female" },
  { value: "male", label: "Male" },
  { value: "nonbinary", label: "Non-binary" },
];

const toDraft = (person: Person): Draft => ({
  display_name: person.display_name,
  kind: person.kind,
  birthday: person.birthday ?? "",
  language: person.language ?? "",
  timezone: person.timezone,
  gender: person.gender ?? "",
  enabled: person.enabled,
  updated_at: person.updated_at,
});

export function PersonPage({ request, errors }: PageProps) {
  const current = useRoute();
  const key = current.params.key ?? "";
  const spec = route("people.person");
  const known = spec.tabs?.some(tab => tab.id === current.params.tab);
  const tab = known ? current.params.tab : "profile";
  const [person, setPerson] = useState<Person>();
  const [missing, setMissing] = useState("");
  const tabs = (spec.tabs ?? []).map(item => ({
    id: item.id, label: item.label, to: pathFor("people.person", { key, tab: item.id }),
  }));

  useEffect(() => {
    let active = true;
    setPerson(undefined);
    setMissing("");
    void request<Person>(`/people/${key}`).then(loaded => {
      if (active) setPerson(loaded);
    }).catch(error => {
      if (!active) return;
      if (error instanceof APIError && error.status === 401) errors(error);
      else setMissing((error as Error).message);
    });
    return () => { active = false; };
  }, [request, key]);

  return <Page title={person?.display_name ?? "Person"}>
    <Tabs tabs={tabs} active={tab} label={`${person?.display_name ?? key} sections`} />
    {missing && <StatusMessage tone="error">{missing}
      {" "}<a href={pathFor("people")}>Back to People</a></StatusMessage>}
    {person && <>
      {tab === "profile" && <ProfilePanel key={key} person={person} onSaved={setPerson} request={request} errors={errors} />}
      {tab === "identities" && <IdentitiesPanel key={key} person={key} request={request} errors={errors} />}
      {tab === "notifications" &&
        <NotificationsEditor key={key} scope={{ kind: "person", key }} request={request} errors={errors} />}
      {tab === "permissions" && <PermissionsPanel key={key} person={key} request={request} errors={errors} />}
      {tab === "preferences" &&
        <PreferencesForm key={key} scope={{ kind: "person", key }} request={request} errors={errors} />}
      {tab === "memories" && <Memories key={key} scope={{ kind: "person", key }} request={request} errors={errors} />}
      {tab === "instructions" &&
        <Instructions key={key} scope={{ kind: "person", key }} request={request} errors={errors} />}
      {tab === "planner" && <JobsList key={key} scope={{ kind: "person", key }} request={request} errors={errors} />}
      {tab === "activity" && <ActivityList key={key} scope={{ kind: "person", key }} request={request} errors={errors} />}
      <DangerZone key={key} person={person} request={request} errors={errors} />
    </>}
  </Page>;
}

function ProfilePanel({ person, request, errors, onSaved }: {
  person: Person;
  request: Request;
  errors: (error: unknown) => void;
  onSaved: (person: Person) => void;
}) {
  const [problem, setProblem] = useState("");
  const form = useSettingsForm<Draft>({
    initial: toDraft(person),
    errors,
    load: () => request<Person>(`/people/${person.key}`).then(toDraft),
    save: async draft => {
      const saved = await request<Person>(`/people/${person.key}`, {
        display_name: draft.display_name.trim(),
        kind: draft.kind,
        birthday: draft.birthday || null,
        language: draft.language.trim() || null,
        timezone: draft.timezone.trim(),
        gender: draft.gender || null,
        enabled: draft.enabled,
        updated_at: draft.updated_at,
      }, "PUT");
      onSaved(saved);
      return toDraft(saved);
    },
  });

  function submit() {
    if (!form.draft.display_name.trim()) {
      setProblem("Give the person a name.");
      return;
    }
    setProblem("");
    void form.save();
  }

  const set = form.set;
  return <>
    <Card title="Profile" appliesTo="This person"
      description="Who this person is to Biflok: their name, their timezone and whether they are answered at all.">
      <TextField label="Name" value={form.draft.display_name} maxLength={128}
        onChange={display_name => set({ display_name })} />
      <Field label="Profile key" hint="Set once, when the person was added, and used by every link to them.">
        <input value={person.key} readOnly />
      </Field>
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
        status={form.status} error={form.error} at={form.draft.updated_at} />
    </Card>
    <InviteCard person={person.key} request={request} errors={errors} />
  </>;
}

function InviteCard({ person, request, errors }: { person: string } & PageProps) {
  const [invite, setInvite] = useState<{ link: string; username: string; expires_at: string }>();
  const [copied, setCopied] = useState("");
  const inviteNow = useAction(() => request<{ token: string; username: string; invite_expires_at: string }>(
    `/people/${person}/invite`, {}), { errors });

  function generate() {
    setCopied("");
    void inviteNow.run().then(result => {
      if (!result) return;
      const link = new URL("/", location.origin);
      link.hash = `/invite/${result.token}`;
      setInvite({ link: link.href, username: result.username, expires_at: result.invite_expires_at });
    });
  }

  async function copy() {
    if (!invite) return;
    try {
      await navigator.clipboard.writeText(invite.link);
      setCopied("Invite link copied.");
    } catch {
      setCopied("The browser blocked the clipboard. Select the link and copy it by hand.");
    }
  }

  return <Card title="Invite to sign in" appliesTo="This person"
    description="A single-use link that opens this console already tied to this person. It replaces any earlier invite."
    actions={<Button variant="primary" busy={inviteNow.busy} onClick={generate}>
      {inviteNow.busy ? "Inviting…" : "Invite to sign in"}</Button>}>
    {inviteNow.error && <StatusMessage tone="error">{inviteNow.error}</StatusMessage>}
    {invite && <>
      <Field label={`One-time link for ${invite.username}`}>
        <input readOnly value={invite.link} onFocus={event => event.currentTarget.select()} />
      </Field>
      <p className="helper">Single use · Expires {dateTime(invite.expires_at)}</p>
      <div className="button-line">
        <Button onClick={() => void copy()}>Copy link</Button>
      </div>
      {copied && <StatusMessage tone="ok">{copied}</StatusMessage>}
    </>}
    {!invite && <p className="helper">Whoever accepts it chooses a password and then sees their own
      Chat, Today and Planner. Their role is set in Settings › Sign-ins.</p>}
  </Card>;
}

function DangerZone({ person, request, errors }: { person: Person } & PageProps) {
  const [confirmation, setConfirmation] = useState("");
  const [problem, setProblem] = useState("");
  const [busy, setBusy] = useState(false);
  const expected = person.key;

  async function erase() {
    if (confirmation !== expected) return;
    setBusy(true);
    setProblem("");
    try {
      // The revision moves whenever a panel saves, so read it fresh before erasing.
      const latest = await request<Person>(`/people/${expected}`);
      await request(`/people/${expected}`, { confirm: confirmation, updated_at: latest.updated_at }, "DELETE");
      navigate("/people");
    } catch (error) {
      if (error instanceof APIError && error.status === 401) errors(error);
      else setProblem((error as Error).message);
    } finally { setBusy(false); }
  }

  return <Card title="Export and erase" appliesTo="This person"
    description="Take everything stored about this person with you, or remove them from Biflok for good.">
    <div className="button-line">
      <a className="secondary" href={`/admin/api/people/${expected}/export`} download={`${expected}-biflok.json`}>
        Export profile and memories
      </a>
    </div>
    <Field label={`Type ${expected} to erase this person`}
      hint="Erasing removes the person, their memories, reminders, turns and links. It cannot be undone.">
      <input value={confirmation} onChange={event => setConfirmation(event.target.value)} />
    </Field>
    <div className="button-line">
      <Button variant="danger" busy={busy} disabled={confirmation !== expected} onClick={() => void erase()}>
        {busy ? "Erasing…" : "Erase person"}
      </Button>
    </div>
    {problem && <StatusMessage tone="error">{problem}</StatusMessage>}
  </Card>;
}
