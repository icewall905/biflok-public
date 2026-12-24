// People › person › Permissions: what a recognized and a verified caller may do as this person.
import type { PageProps } from "../../lib/api";
import { Card, Checkbox, SaveBar, StatusMessage, useSettingsForm } from "../../ui";

type Rule = { memory: boolean; schedule: boolean; device_writes: boolean };
type Permissions = { updated_at: string; recognized: Rule; verified: Rule };

const operations = [
  { key: "memory", label: "Memories",
    hint: "Keep what was said, and offer a suggestion before using it." },
  { key: "schedule", label: "Reminders and timers",
    hint: "Set, move and cancel them on this person's behalf." },
  { key: "device_writes", label: "Device writes",
    hint: "Locks, doors and messages — anything the house does not treat as its own." },
] as const;

const levels = [
  { id: "recognized", label: "Recognized",
    blurb: "A voice or device Biflok is fairly sure of. It may still be someone else in the room." },
  { id: "verified", label: "Verified",
    blurb: "An identity that cannot be anybody else, such as a console sign-in." },
] as const;

const blank: Permissions = {
  updated_at: "",
  recognized: { memory: true, schedule: true, device_writes: true },
  verified: { memory: true, schedule: true, device_writes: true },
};

export function PermissionsPanel({ person, request, errors }: { person: string } & PageProps) {
  const path = `/people/${person}/permissions`;
  const form = useSettingsForm<Permissions>({
    initial: blank,
    errors,
    load: () => request<Permissions>(path),
    save: draft => request<Permissions>(path, draft, "PUT"),
  });
  const edit = (level: "recognized" | "verified", key: keyof Rule, value: boolean) =>
    form.set(current => level === "recognized"
      ? { ...current, recognized: { ...current.recognized, [key]: value } }
      : { ...current, verified: { ...current.verified, [key]: value } });

  return <Card title="Permissions" appliesTo="This person"
    description="What Biflok may do when it is this person speaking. A probable voice never gets any of this.">
    {levels.map(level => <fieldset key={level.id}>
      <legend>{level.label}</legend>
      <p className="helper">{level.blurb}</p>
      {operations.map(operation => <Checkbox key={operation.key} label={operation.label}
        checked={form.draft[level.id][operation.key]}
        disabled={operation.key === "device_writes" && level.id === "recognized"}
        hint={operation.key === "device_writes" && level.id === "recognized"
          ? "A recognized voice writes devices only as far as Device control allows, not per person."
          : operation.hint}
        onChange={value => edit(level.id, operation.key, value)} />)}
    </fieldset>)}
    <p className="helper">A child is held to the household's limits for children whatever is set here.</p>
    {form.error && <StatusMessage tone="error">{form.error}</StatusMessage>}
    <SaveBar saving={form.saving} dirty={form.dirty} onSave={() => void form.save()} onDiscard={form.discard}
      status={form.status} at={form.draft.updated_at} />
  </Card>;
}
