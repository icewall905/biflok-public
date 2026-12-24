// People › Unrecognized voices: everyone Biflok has heard, and the person each one belongs to.
import { useEffect, useState } from "react";
import type { PageProps, Request } from "../../lib/api";
import { navigate } from "../../lib/router";
import { Card, Checkbox, DataTable, Page, StatusMessage, Tabs } from "../../ui";
import { peopleTabs, type Person } from "./index";
import { dateTime } from "../../lib/locale";

export type Heard = {
  kind: "speaker_id" | "ha_user" | "device";
  value: string;
  label: string | null;
  ha_person: string | null;
  first_seen_at: string;
  seen_at: string;
  turn_count: number;
  last_status: string | null;
  last_satellite_id: string | null;
  last_area_id: string | null;
  dismissed: boolean;
  person_key: string | null;
  display_name: string | null;
  person_kind: string | null;
};

const kindLabel = { speaker_id: "Voice", ha_user: "Home Assistant user", device: "Device" };

function ago(iso: string) {
  const seconds = (Date.now() - new Date(iso).getTime()) / 1000;
  if (seconds < 90) return "just now";
  if (seconds < 5400) return `${Math.round(seconds / 60)} min ago`;
  if (seconds < 129600) return `${Math.round(seconds / 3600)} h ago`;
  return `${Math.round(seconds / 86400)} days ago`;
}

function slug(text: string) {
  return text.toLowerCase().replace(/[^a-z0-9_-]+/g, "-").replace(/^[-_]+|[-_]+$/g, "").slice(0, 64) || "person";
}

function place(row: Heard) {
  if (row.last_area_id) return row.last_area_id.replace(/_/g, " ");
  return row.last_satellite_id?.replace(/^assist_satellite\./, "").replace(/_assist_satellite$/, "").replace(/_/g, " ") ?? "—";
}

export function PeopleVoicesPage({ request, errors }: PageProps) {
  const [people, setPeople] = useState<{ key: string; display_name: string }[]>([]);
  useEffect(() => {
    void request<Person[]>("/people")
      .then(rows => setPeople(rows.map(row => ({ key: row.key, display_name: row.display_name }))))
      .catch(errors);
  }, [request]);
  const heard = () => void request<Person[]>("/people").then(rows =>
    setPeople(rows.map(row => ({ key: row.key, display_name: row.display_name })))).catch(errors);
  return <Page title="Unrecognized voices">
    <Tabs tabs={peopleTabs} active="people.voices" />
    <HeardPanel request={request} errors={errors} people={people} changed={heard}
      open={key => navigate(`/people/${key}/profile`)} />
  </Page>;
}

export function HeardPanel({ request, errors, people, changed, open }: {
  request: Request;
  errors: (error: unknown) => void;
  people: { key: string; display_name: string }[];
  changed: () => void;
  open: (key: string) => void;
}) {
  const [rows, setRows] = useState<Heard[]>();
  const [showHidden, setShowHidden] = useState(false);
  const refresh = () => request<Heard[]>("/people/heard").then(setRows);
  useEffect(() => { void refresh().catch(errors); }, []);
  const change = (row: Heard, body: object) =>
    void request("/people/heard", { kind: row.kind, value: row.value, ...body })
      .then(refresh).then(changed).catch(errors);
  const link = (row: Heard, target: string) => {
    if (target === "__new") {
      const name = row.label ?? row.value;
      change(row, { create: { key: slug(name), display_name: name, kind: "guest", timezone: "UTC", enabled: true } });
    } else change(row, { person_key: target || null });
  };
  const hidden = (rows ?? []).filter(row => row.dismissed).length;
  const visible = (rows ?? []).filter(row => showHidden || !row.dismissed);
  if (!rows) return <Card title="Heard from"><StatusMessage tone="info">Loading who Biflok has heard…</StatusMessage></Card>;
  return <Card title="Heard from" appliesTo="Whole household"
    description="A recognized voice gets a guest person automatically; link it here so Biflok knows who is speaking."
    actions={hidden > 0
      ? <Checkbox label={`Show ${hidden} hidden`} checked={showHidden} onChange={setShowHidden} />
      : undefined}>
    <DataTable rows={visible} rowKey={row => `${row.kind}:${row.value}`}
      empty={rows.length
        ? "Every voice is hidden. Show them to link one to a person."
        : "Nobody yet. Talk to a satellite running the voice-ID proxy and it appears here."}
      columns={[
        { key: "who", header: "Who", render: row => <>
          <strong>{row.label ?? row.value}</strong>
          <small>{kindLabel[row.kind]} · {row.value}{row.last_status ? ` · ${row.last_status}` : ""}</small>
        </> },
        { key: "seen_at", header: "Last heard", text: row => row.seen_at,
          render: row => <span title={dateTime(row.seen_at)}>{ago(row.seen_at)}</span> },
        { key: "turn_count", header: "Turns", align: "end", text: row => row.turn_count },
        { key: "place", header: "Where", text: place },
        { key: "person", header: "Person", render: row => <>
          <select aria-label={`Person for ${row.label ?? row.value}`} value={row.person_key ?? ""}
            onChange={event => link(row, event.target.value)}>
            <option value="">Not linked</option>
            {people.map(person => <option key={person.key} value={person.key}>{person.display_name}</option>)}
            <option value="__new">New person from this…</option>
          </select>
          {row.person_key && row.person_kind === "guest" && <small>Guest</small>}
        </> },
      ]}
      actions={row => row.person_key
        ? <button type="button" className="link" onClick={() => open(row.person_key!)}>Open</button>
        : <button type="button" className="link" onClick={() => change(row, { dismissed: !row.dismissed })}>
          {row.dismissed ? "Unhide" : "Hide"}</button>} />
  </Card>;
}
