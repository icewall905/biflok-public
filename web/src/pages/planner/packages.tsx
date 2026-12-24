import { useEffect, useState, type FormEvent } from "react";

import type { PageProps, Request } from "../../lib/api";
import { date } from "../../lib/format";
import {
  Button, Card, ConfirmButton, DataTable, SelectField, StatusMessage, TextField,
  type Column,
} from "../../ui";

type ParcelSource = "voice" | "mail" | "console" | "watch";
type Parcel = {
  id: number;
  carrier: string;
  number: string;
  label: string | null;
  status: string;
  last_event: string | null;
  eta: string | null;
  delivered_at: string | null;
  source: ParcelSource;
  created_at: string;
  url?: string;
};

// The carriers the server reads a number for; any other name it cannot place.
const carriers = ["PostNord", "GLS", "DAO", "Bring", "UPS", "DHL", "FedEx", "USPS"] as const;
// Statuses the carrier page is likely to say, offered as suggestions rather than as a menu,
// because a watch keeps whatever the page said and a select would lose every other word.
const measures = ["unknown", "in transit", "out for delivery", "delivered", "exception", "archived"];

type Draft = { number: string; carrier: string; label: string };
const blank: Draft = { number: "", carrier: "", label: "" };
type Edit = { id: number; label: string; status: string };

const said = (parcel: Parcel) => parcel.status.trim().toLowerCase();
const delivered = (parcel: Parcel) => parcel.delivered_at !== null || said(parcel) === "delivered";
const archived = (parcel: Parcel) => said(parcel) === "archived";
const stateLabel = (parcel: Parcel) =>
  archived(parcel) ? "Archived"
    : delivered(parcel) ? "Delivered"
      : parcel.status.trim() ? parcel.status : "No update yet";

const columns: readonly Column<Parcel>[] = [
  { key: "carrier", header: "Carrier" },
  { key: "number", header: "Number", render: row => <>
    <span className="parcel-number">{row.number}</span>
    {row.url && <a href={row.url} target="_blank" rel="noreferrer"><small className="field-hint">Tracking page</small></a>}
  </> },
  { key: "label", header: "Label", render: row => row.label || <span className="helper">No label</span> },
  { key: "status", header: "Status", render: stateLabel },
  { key: "eta", header: "Expected", render: row => row.eta
    ? <>{date.format(new Date(row.eta))}{delivered(row) && <small className="field-hint">was expected</small>}</>
    : "Not said yet" },
  { key: "last_event", header: "Last event",
    render: row => row.last_event || <span className="helper">Nothing yet</span> },
  { key: "delivered_at", header: "Delivered", render: row => row.delivered_at
    ? date.format(new Date(row.delivered_at))
    : archived(row) ? "Archived before it arrived" : "Not yet" },
];

type ParcelEvent = Pick<Parcel, "id" | "status" | "last_event" | "eta" | "delivered_at"> & {
  observed_at: string;
};
type ParcelHistory = { events: ParcelEvent[]; next_before: number | null };

function PackageHistory({ parcel, request, onClose }: { parcel: Parcel; request: Request; onClose: () => void }) {
  const [history, setHistory] = useState<ParcelHistory>();
  const [busy, setBusy] = useState(true);
  const [problem, setProblem] = useState("");
  const endpoint = `/me/packages/${parcel.id}/history`;

  useEffect(() => {
    let active = true;
    void request<ParcelHistory>(endpoint).then(result => {
      if (active) setHistory(result);
    }).catch(() => {
      if (active) setProblem("Package history could not be loaded.");
    }).finally(() => {
      if (active) setBusy(false);
    });
    return () => { active = false; };
  }, [endpoint, request]);

  async function loadOlder() {
    if (!history?.next_before) return;
    setBusy(true);
    setProblem("");
    try {
      const result = await request<ParcelHistory>(`${endpoint}?before=${history.next_before}`);
      setHistory({ events: [...history.events, ...result.events], next_before: result.next_before });
    } catch {
      setProblem("Older tracking updates could not be loaded.");
    } finally {
      setBusy(false);
    }
  }

  return <Card title={`Tracking history · ${parcel.label || parcel.number}`}
    actions={<Button onClick={onClose}>Close history</Button>}>
    {problem && <StatusMessage tone="warn">{problem}</StatusMessage>}
    {busy && !history && <p role="status">Loading tracking updates…</p>}
    {history?.events.length === 0 && <p>No tracking updates yet.</p>}
    {!!history?.events.length && <ol>
      {history.events.map(event => <li key={event.id}>
        <strong>{event.status}</strong> · <time dateTime={event.observed_at}>{date.format(new Date(event.observed_at))}</time>
        {event.last_event && <div>{event.last_event}</div>}
        {event.eta && <small className="field-hint">Expected {date.format(new Date(event.eta))}</small>}
        {event.delivered_at && <small className="field-hint">Delivered {date.format(new Date(event.delivered_at))}</small>}
      </li>)}
    </ol>}
    {history?.next_before && <Button busy={busy} onClick={() => void loadOlder()}>Load older updates</Button>}
  </Card>;
}

export function PackagesPage({ request, errors }: PageProps) {
  const [parcels, setParcels] = useState<Parcel[]>();
  const [failed, setFailed] = useState(false);
  const [draft, setDraft] = useState<Draft>(blank);
  const [editing, setEditing] = useState<Edit>();
  const [historyId, setHistoryId] = useState<number>();
  const [saving, setSaving] = useState(false);
  const [busy, setBusy] = useState("");
  const [notice, setNotice] = useState("");
  const [problem, setProblem] = useState("");

  const load = () => request<Parcel[]>("/me/packages")
    .then(listed => { setParcels(listed); setFailed(false); })
    .catch(error => { setFailed(true); setParcels([]); errors(error); });
  useEffect(() => { void load(); }, [request]);

  const locked = saving || !!busy;
  const edited = parcels?.find(parcel => parcel.id === editing?.id);
  const historyParcel = parcels?.find(parcel => parcel.id === historyId);
  const update = (changes: Partial<Draft>) => setDraft(current => ({ ...current, ...changes }));

  function add(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const number = draft.number.trim();
    if (!number) return;
    const body: { number: string; carrier?: string; label?: string } = { number };
    if (draft.carrier) body.carrier = draft.carrier;
    const label = draft.label.trim();
    if (label) body.label = label;
    setSaving(true);
    setNotice("");
    setProblem("");
    void request<Parcel>("/me/packages", body)
      .then(parcel => {
        // The server answers 200 with the row that is already there for a repeat, so a
        // number this page already listed was not added again.
        const kept = parcels?.some(listed => listed.id === parcel.id) ?? false;
        setDraft(blank);
        setNotice(kept
          ? `Already tracking ${parcel.carrier} ${parcel.number}; nothing changed.`
          : `${parcel.carrier} ${parcel.number} is being tracked. Biflok reads the carrier's page and `
            + "tells you when the status changes.");
        return load();
      })
      .catch(errors)
      .finally(() => setSaving(false));
  }

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!editing || !edited) return;
    const label = editing.label.trim();
    const status = editing.status.trim();
    if (!status) {
      setProblem("A package keeps a status: say what it is, or use Archived.");
      return;
    }
    const change: { label?: string | null; status?: string } = {};
    if (label !== (edited.label ?? "").trim()) change.label = label || null;
    if (status !== edited.status.trim()) change.status = status;
    if (!Object.keys(change).length) {
      setEditing(undefined);
      return;
    }
    setBusy(`edit-${edited.id}`);
    setNotice("");
    setProblem("");
    void request<Parcel>(`/me/packages/${edited.id}`, change, "PATCH")
      .then(() => {
        setEditing(undefined);
        setNotice("Package saved.");
        return load();
      })
      .catch(errors)
      .finally(() => setBusy(""));
  }

  function setStatus(parcel: Parcel, status: string, message: string) {
    setBusy(`status-${parcel.id}`);
    setNotice("");
    setProblem("");
    void request<Parcel>(`/me/packages/${parcel.id}`, { status }, "PATCH")
      .then(() => {
        setEditing(current => (current?.id === parcel.id ? undefined : current));
        setNotice(message);
        return load();
      })
      .catch(errors)
      .finally(() => setBusy(""));
  }

  function remove(parcel: Parcel) {
    setBusy(`delete-${parcel.id}`);
    setNotice("");
    setProblem("");
    void request(`/me/packages/${parcel.id}`, {}, "DELETE")
      .then(() => {
        setEditing(current => (current?.id === parcel.id ? undefined : current));
        setNotice("Package deleted.");
        return load();
      })
      .catch(errors)
      .finally(() => setBusy(""));
  }

  const actions = (parcel: Parcel) => <>
    <Button variant="link" disabled={locked} onClick={() => {
      setHistoryId(parcel.id);
      setEditing(undefined);
    }} aria-label={`History for ${parcel.label || parcel.number}`}>History</Button>
    <Button variant="link" disabled={locked} onClick={() => {
      setEditing({ id: parcel.id, label: parcel.label ?? "", status: parcel.status });
      setHistoryId(undefined);
      setNotice("");
      setProblem("");
    }}>Edit</Button>
    {archived(parcel)
      ? <Button variant="link" disabled={locked} busy={busy === `status-${parcel.id}`}
        onClick={() => setStatus(parcel, delivered(parcel) ? "delivered" : "unknown",
          "Taken out of the archive.")}>Unarchive</Button>
      : delivered(parcel)
        ? <Button variant="link" disabled={locked} busy={busy === `status-${parcel.id}`}
          onClick={() => setStatus(parcel, "archived", "Archived. It keeps its last event instead of being deleted.")}>
          Archive</Button>
        : null}
    <ConfirmButton variant="link" onConfirm={() => remove(parcel)} busy={busy === `delete-${parcel.id}`}
      confirmLabel="Stop tracking">Delete</ConfirmButton>
  </>;

  return <>
    <Card title="Your packages" appliesTo="You" description="The packages on their way to you."
      actions={editing !== undefined && <Button onClick={() => setEditing(undefined)}>Close editor</Button>}>
      {notice && <StatusMessage tone="ok">{notice}</StatusMessage>}
      <DataTable columns={columns} rows={parcels ?? []} rowKey={row => row.id} actions={actions}
        loading={!parcels} empty={failed
          ? "Your packages could not be loaded. Reload the page to try again."
          : "No packages are being tracked. Add one below, or ask Biflok by voice or from a shipping email."} />
    </Card>

    {historyParcel && <PackageHistory key={historyParcel.id} parcel={historyParcel} request={request}
      onClose={() => setHistoryId(undefined)} />}

    {editing && edited && <Card title={`Edit ${edited.carrier} ${edited.number}`} appliesTo="You"
      description="The label you know it by, and the status the carrier last said.">
      <form onSubmit={save}>
        {problem && <StatusMessage tone="warn">{problem}</StatusMessage>}
        <TextField label="Label" value={editing.label} maxLength={120} disabled={locked}
          placeholder="The new litter box" hint="Clear it to remove the label."
          onChange={label => setEditing(current => current && { ...current, label })} />
        <TextField label="Status" value={editing.status} maxLength={40} disabled={locked}
          list="parcel-statuses" hint="Whatever the carrier last said, or Archived to put it away without deleting it."
          onChange={status => setEditing(current => current && { ...current, status })} />
        <datalist id="parcel-statuses">
          {measures.map(measure => <option key={measure} value={measure} />)}
        </datalist>
        <div className="button-line">
          <Button variant="primary" type="submit" busy={busy === `edit-${edited.id}`}>Save package</Button>
          <Button disabled={locked} onClick={() => setEditing(undefined)}>Cancel</Button>
        </div>
      </form>
    </Card>}

    <Card title="Add a package" appliesTo="You"
      description="One tracking number is enough to start watching a package.">
      <form onSubmit={add}>
        <TextField label="Tracking number" value={draft.number} maxLength={64} required disabled={saving}
          placeholder="RR123456789DK" onChange={number => update({ number })} />
        <SelectField label="Carrier" value={draft.carrier} disabled={saving}
          options={[{ value: "", label: "Let Biflok work it out" },
            ...carriers.map(carrier => ({ value: carrier, label: carrier }))]}
          hint="A bare number does not say which carrier has it, so choose one when Biflok cannot read the carrier from the number itself."
          onChange={carrier => update({ carrier })} />
        <TextField label="Label" value={draft.label} maxLength={120} disabled={saving}
          placeholder="The new litter box" hint="Optional. The name you know this package by."
          onChange={label => update({ label })} />
        <div className="button-line">
          <Button variant="primary" type="submit" busy={saving} disabled={!draft.number.trim()}>
            Add package</Button>
        </div>
      </form>
    </Card>
  </>;
}
