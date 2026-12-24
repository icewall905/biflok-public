// People › person › Identities & devices: every account, voice and device that is this person.
import { useEffect, useState } from "react";
import type { PageProps } from "../../lib/api";
import { Button, Card, SaveBar, SelectField, StatusMessage, TextField, useSettingsForm } from "../../ui";

export const identityKinds = [
  ["ha_user", "Home Assistant user"], ["ha_person", "Home Assistant person"], ["speaker_id", "Voice ID"],
  ["device", "Personal device"], ["matrix", "Matrix account"], ["console_user", "Console user"],
] as const;

type Identity = { kind: string; value: string; trust?: string };
type IdentityList = { updated_at: string; identities: Identity[] };
type Observed = { kind: string; value: string; label: string | null };

const kindLabel = (kind: string) => identityKinds.find(([value]) => value === kind)?.[1] ?? kind;
const blank = (): Identity => ({ kind: "speaker_id", value: "" });

export function IdentitiesPanel({ person, request, errors }: { person: string } & PageProps) {
  const path = `/people/${person}/identities`;
  const [observed, setObserved] = useState<Observed[]>([]);
  const [problem, setProblem] = useState("");

  useEffect(() => {
    void request<Observed[]>("/people/unmapped-identities").then(setObserved).catch(errors);
  }, [request]);

  const form = useSettingsForm<IdentityList>({
    initial: { updated_at: "", identities: [] },
    errors,
    load: () => request<IdentityList>(path),
    save: async draft => {
      const identities = draft.identities
        .filter(item => item.value.trim())
        .map(({ kind, value }) => ({ kind, value: value.trim() }));
      if (new Set(identities.map(item => `${item.kind}:${item.value}`)).size !== identities.length) {
        setProblem("Each identity can be linked only once.");
        return draft;
      }
      setProblem("");
      return request<IdentityList>(path, { updated_at: draft.updated_at, identities }, "PUT");
    },
  });

  const rows = form.draft.identities;
  const change = (index: number, patch: Partial<Identity>) =>
    form.set({ identities: rows.map((item, place) => place === index ? { ...item, ...patch } : item) });
  const unseen = observed.filter(item => !rows.some(known => known.kind === item.kind && known.value === item.value));

  return <Card title="Identities & devices" appliesTo="This person"
    description="Every Home Assistant user, voice and device Biflok should take for this person. A console user identity is also how they sign in.">
    {problem && <StatusMessage tone="error">{problem}</StatusMessage>}
    {!rows.length && <p className="helper">Nothing is linked yet, so nothing this person says is taken as them.</p>}
    {rows.map((item, index) => <fieldset key={index}>
      <legend>{kindLabel(item.kind)} {index + 1}</legend>
      <SelectField label="Kind" value={item.kind}
        options={identityKinds.map(([value, label]) => ({ value, label }))}
        hint={item.kind === "ha_user" ? "The 32-character Home Assistant user ID, not the name shown in Home Assistant."
          : item.kind === "ha_person" ? "An entity id such as person.hugo."
            : undefined}
        onChange={kind => change(index, { kind })} />
      <TextField label="Value" value={item.value} maxLength={128}
        onChange={value => change(index, { value })} />
      <div className="button-line">
        <Button variant="secondary" onClick={() =>
          form.set({ identities: rows.filter((_, place) => place !== index) })}>Remove</Button>
      </div>
    </fieldset>)}
    <div className="button-line">
      <Button variant="secondary" onClick={() => form.set({ identities: [...rows, blank()] })}>Add identity</Button>
    </div>
    {!!unseen.length && <SelectField label="Recently heard, not linked to anybody" value=""
      options={[{ value: "", label: "Choose one to link" },
        ...unseen.map(item => ({ value: `${item.kind}:${item.value}`,
          label: `${kindLabel(item.kind)} · ${item.label ?? item.value}` }))]}
      hint="Voices and devices appear here after they have spoken to Biflok."
      onChange={value => {
        const found = unseen.find(item => `${item.kind}:${item.value}` === value);
        if (found) form.set({ identities: [...rows, { kind: found.kind, value: found.value }] });
      }} />}
    <SaveBar saving={form.saving} dirty={form.dirty} onSave={() => void form.save()} onDiscard={form.discard}
      status={form.status} error={form.error} at={form.draft.updated_at} />
  </Card>;
}