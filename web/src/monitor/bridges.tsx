// Monitoring › Bridges: the connections Biflok talks through, and the entities each one reports.
import { useCallback, useEffect, useState } from "react";
import { APIError, api, query } from "../lib/api";
import { Badge, Button, Card, DataTable, Page, SelectField, StatusMessage, TextField,
  type Column } from "../ui";

type Inventory = { connections: number; bridges: Record<string, number> };
type Entity = { id: string; state: string; area_id: string | null };
type Snapshot = { domains: string[]; areas: string[]; entities: Entity[] };

const columns: readonly Column<Entity>[] = [
  { key: "id", header: "Entity", text: row => row.id },
  { key: "state", header: "State", text: row => row.state },
  { key: "area_id", header: "Area", text: row => row.area_id ?? "", render: row => row.area_id ?? "—" },
];

export function BridgesPage({ errors }: { errors: (error: unknown) => void }) {
  const [inventory, setInventory] = useState<Inventory>();
  const [selected, setSelected] = useState("");
  const [draft, setDraft] = useState({ domain: "", area: "", search: "" });
  const [filters, setFilters] = useState(draft);
  const [snapshot, setSnapshot] = useState<Snapshot>();
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const [nonce, setNonce] = useState(0);

  const report = useCallback((error: unknown) => {
    if (error instanceof APIError && error.status === 401) errors(error);
    else setProblem((error as Error).message);
  }, [errors]);

  useEffect(() => {
    let active = true;
    setBusy(true);
    setProblem("");
    void api<Inventory>(`/workbench/bridges${query({ refresh: nonce })}`)
      .then(next => { if (active) setInventory(next); })
      .catch(error => { if (active) report(error); })
      .finally(() => { if (active) setBusy(false); });
    return () => { active = false; };
  }, [nonce, report]);

  useEffect(() => {
    if (!selected) {
      setSnapshot(undefined);
      return;
    }
    let active = true;
    setBusy(true);
    setProblem("");
    const params = Object.fromEntries(Object.entries({ ...filters, refresh: nonce })
      .filter(([, value]) => value !== "").map(([key, value]) => [key, String(value)]));
    void api<Snapshot>(`/workbench/bridges/${encodeURIComponent(selected)}${query(params)}`)
      .then(next => { if (active) setSnapshot(next); })
      .catch(error => { if (active) report(error); })
      .finally(() => { if (active) setBusy(false); });
    return () => { active = false; };
  }, [selected, filters, nonce, report]);

  const bridges = Object.entries(inventory?.bridges ?? {});

  return <Page title="Bridges" actions={
    <Button variant="secondary" busy={busy} onClick={() => setNonce(value => value + 1)}>Refresh bridges</Button>
  }>
    {problem && <StatusMessage tone="error">{problem}</StatusMessage>}
    <Card title="Connections" description="Each bridge is one Home Assistant connection that reports its entities."
      actions={<Badge tone={inventory?.connections ? "ok" : "muted"}>
        {inventory ? `${inventory.connections} active` : "Reading…"}</Badge>}>
      {bridges.length === 0 && inventory
        ? <p className="helper">No bridge is connected. Start the Home Assistant integration to fill this page.</p>
        : <>
          <SelectField label="Bridge" value={selected}
            options={[{ value: "", label: "Choose a bridge" },
              ...bridges.map(([id, count]) => ({ value: id, label: `${id} · ${count} entities` }))]}
            onChange={id => { setSelected(id); setDraft({ domain: "", area: "", search: "" }); setFilters({ domain: "", area: "", search: "" }); }} />
          {selected && <form className="workbench-filters" onSubmit={event => { event.preventDefault(); setFilters(draft); }}>
            <SelectField label="Domain" value={draft.domain}
              options={[{ value: "", label: "All domains" },
                ...(snapshot?.domains ?? []).map(domain => ({ value: domain, label: domain }))]}
              onChange={domain => setDraft({ ...draft, domain })} />
            <SelectField label="Area" value={draft.area}
              options={[{ value: "", label: "All areas" },
                ...(snapshot?.areas ?? []).map(area => ({ value: area, label: area }))]}
              onChange={area => setDraft({ ...draft, area })} />
            <TextField label="Search" value={draft.search} maxLength={160}
              hint="Matches an entity ID or its state."
              onChange={search => setDraft({ ...draft, search })} />
            <div className="button-line">
              <Button variant="primary" type="submit" busy={busy} disabled={busy}>Apply filters</Button>
              <Button variant="secondary" disabled={busy}
                onClick={() => { setDraft({ domain: "", area: "", search: "" }); setFilters({ domain: "", area: "", search: "" }); }}>
                Clear</Button>
            </div>
          </form>}
        </>}
    </Card>

    {selected && <Card title={`Entities on ${selected}`}
      description="What this bridge last reported, filtered by domain, area and text."
      actions={snapshot ? <Badge>{snapshot.entities.length} shown</Badge> : undefined}>
      <DataTable columns={columns} rows={snapshot?.entities ?? []} rowKey={row => row.id}
        loading={busy && !snapshot}
        empty={problem ? "The entities could not be loaded." : "No entity matches these filters."} />
    </Card>}
  </Page>;
}
