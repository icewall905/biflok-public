import { useEffect, useState, type FormEvent } from "react";
import { APIError, api, query } from "../lib/api";
import { capitalised } from "../lib/format";
import { Link } from "../lib/router";
import { Button, Card, Checkbox, Field, SelectField, StatusMessage, TextField } from "../ui";

export type ToolSourceKind = "mcp" | "openapi" | "sql";

export type McpSelection = {
  kind: "mcp"; server: string; tools: string[]; roles: Array<"adult" | "child">;
  tool_roles?: Record<string, Array<"adult" | "child">>;
};

export type ToolSourceDefinition = McpSelection | { kind: "openapi" | "sql"; [field: string]: unknown };

export type ToolSourceItem = { name: string; enabled: boolean; definition: ToolSourceDefinition; updated_at: string };

export type ToolSourceView = {
  sources: ToolSourceItem[];
  tools: string[];
  errors: Array<{ source: string; error: string }>;
  mcp_servers: Record<string, string[]>;
};

export type ToolSourceDraft = {
  name: string; enabled: boolean; kind: ToolSourceKind; updatedAt?: string;
  mcp: McpSelection; json: string;
};

export const sourceKinds = { mcp: "MCP", openapi: "OpenAPI", sql: "SQL function" };

export const sourceExamples = {
  openapi: {
    base_url: "https://catalog.example.invalid",
    operations: ["catalog.lookup"],
    spec: { openapi: "3.0.3", info: { title: "Catalog", version: "1.0.0" },
      paths: { "/items": { get: { operationId: "catalog.lookup",
        responses: { "200": { description: "Catalog items" } } } } } },
  },
  sql: { tool_id: "catalog.lookup", description: "List catalog items", function: "catalog_lookup", parameters: [], access: "read" },
};

export function sourceJson(kind: ToolSourceKind, definition?: ToolSourceDefinition) {
  if (kind === "mcp") return "";
  if (!definition) return JSON.stringify(sourceExamples[kind], null, 2);
  const { kind: _kind, ...config } = definition;
  return JSON.stringify(config, null, 2);
}

export function ToolSourcesCard({ errors, toolsEnabled }: {
  errors: (error: unknown) => void;
  toolsEnabled: boolean;
}) {
  const [view, setView] = useState<ToolSourceView>();
  const [draft, setDraft] = useState<ToolSourceDraft>();
  const [removing, setRemoving] = useState<ToolSourceItem>();
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const [notice, setNotice] = useState("");
  const servers = Object.keys(view?.mcp_servers ?? {}).sort();
  const gateway = servers.find(name => /^(?:homelab|homelab_gateway|mcp_gateway|gateway)$/.test(name));
  const approved = draft ? view?.mcp_servers[draft.mcp.server] ?? [] : [];
  const toolOptions = draft ? [...new Set([...approved, ...draft.mcp.tools])].sort() : [];

  function report(error: unknown) {
    if (error instanceof APIError && error.status === 401) errors(error);
    else setProblem((error as Error).message);
  }

  async function load() {
    setView(await api<ToolSourceView>("/tool-sources"));
  }

  async function refresh() {
    setBusy(true);
    setProblem("");
    try { await load(); }
    catch (error) { report(error); }
    finally { setBusy(false); }
  }

  useEffect(() => { void refresh(); }, []);

  function open(source?: ToolSourceItem) {
    const kind = source?.definition.kind ?? (servers.length ? "mcp" : "openapi");
    setNotice("");
    setProblem("");
    setDraft({
      name: source?.name ?? "", enabled: source?.enabled ?? true, updatedAt: source?.updated_at, kind,
      mcp: source?.definition.kind === "mcp" ? source.definition
        : { kind: "mcp", server: servers[0] ?? "", tools: [], roles: ["adult"] },
      json: sourceJson(kind, source?.definition),
    });
  }

  function edit(patch: Partial<ToolSourceDraft>) {
    setDraft(current => current ? { ...current, ...patch } : current);
    setProblem("");
  }

  function openGateway(server: string) {
    setProblem("");
    setNotice("");
    setDraft({
      name: "homelab", enabled: true, kind: "mcp", json: "",
      mcp: {kind: "mcp", server, tools: (view?.mcp_servers[server] ?? []).slice(0, 64), roles: ["adult"]},
    });
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!draft || busy) return;
    setBusy(true);
    setNotice("");
    setProblem("");
    try {
      let definition: ToolSourceDefinition = draft.mcp;
      if (draft.kind === "mcp") {
        if (!draft.mcp.server || !draft.mcp.tools.length || !draft.mcp.roles.length) {
          throw new Error("Choose a server, at least one tool, and at least one role.");
        }
        if (draft.enabled && draft.mcp.tools.some(tool => !approved.includes(tool))) {
          throw new Error("Deselect tools outside the server’s approved list, or save the source as disabled.");
        }
        definition = {
          ...draft.mcp,
          tool_roles: Object.fromEntries(Object.entries(draft.mcp.tool_roles ?? {}).filter(
            ([tool, roles]) => draft.mcp.tools.includes(tool) && roles.every(role => draft.mcp.roles.includes(role)),
          )),
        };
      } else {
        const config: unknown = JSON.parse(draft.json);
        if (!config || typeof config !== "object" || Array.isArray(config)) {
          throw new Error("Enter a JSON object for the source definition.");
        }
        definition = { ...config, kind: draft.kind };
      }
      const version: Record<string, string> = draft.updatedAt
        ? { expected_updated_at: draft.updatedAt } : { create_only: "true" };
      const path = "/tool-sources/" + encodeURIComponent(draft.name) + query({ ...version, enabled: String(draft.enabled) });
      await api<ToolSourceItem>(path, definition, "PUT");
      setDraft(undefined);
      setNotice(`Saved ${draft.name}.`);
      await load();
    } catch (error) {
      report(error instanceof SyntaxError ? new Error("The source definition contains invalid JSON.") : error);
    } finally { setBusy(false); }
  }

  async function remove() {
    if (!removing || busy) return;
    setBusy(true);
    setNotice("");
    setProblem("");
    try {
      await api("/tool-sources/" + encodeURIComponent(removing.name) +
        query({ expected_updated_at: removing.updated_at }), undefined, "DELETE");
      setRemoving(undefined);
      setNotice(`Removed ${removing.name}.`);
      await load();
    } catch (error) { report(error); }
    finally { setBusy(false); }
  }

  return <Card title="Tool sources" appliesTo="Whole household" className="tool-sources"
    description="Extra tool sets Biflok may call: an MCP server, an OpenAPI service or a SQL function.">
    <p className="helper">
      Tool calling is {toolsEnabled ? "enabled" : "disabled"}; change it under{" "}
      <Link to="/settings/models">Models &amp; runtime</Link>.
    </p>
    <div className="tool-source-layout">
      <div>
        {view && <div className="button-line">
          <Button variant="primary" disabled={busy || !!draft || !!removing} onClick={() => open()}>
            Add a source
          </Button>
          {gateway && <Button variant="secondary" disabled={busy || !!draft || !!removing
            || view.sources.some(source => source.name === "homelab")}
            onClick={() => openGateway(gateway)}>Homelab MCP gateway</Button>}
          <Button variant="secondary" busy={busy} onClick={() => void refresh()}>Refresh the status</Button>
        </div>}
        {!view && !problem && <p className="helper" role="status">Loading tool sources…</p>}
        {!view && problem && <Button variant="secondary" busy={busy} onClick={() => void refresh()}>Try again</Button>}
        {view && (view.sources.length ? <ul className="tool-source-list">
          {view.sources.map(source => {
            const failure = view.errors.find(entry => entry.source === source.name);
            return <li key={source.name}>
              <div><h3>{source.name}</h3>
                <p className="helper">{sourceKinds[source.definition.kind]} · {failure ? "Registration failed" : source.enabled ? "Enabled" : "Disabled"}</p>
                {failure && <StatusMessage tone="error">{failure.error}</StatusMessage>}
              </div>
              <div className="button-line">
                <Button variant="secondary" disabled={busy || !!draft || !!removing}
                  onClick={() => open(source)}>{`Edit ${source.name}`}</Button>
                <Button variant="secondary" disabled={busy || !!draft || !!removing}
                  onClick={() => { setRemoving(source); setNotice(""); setProblem(""); }}>
                  {`Remove ${source.name}`}
                </Button>
              </div>
            </li>;
          })}
        </ul> : <p className="helper">No tool sources configured.</p>)}
      </div>
      <div>
        {view && <><h3>Registered tools</h3>
          {view.tools.length ? <ul className="registered-tools">{view.tools.map(tool => <li key={tool}><code>{tool}</code></li>)}</ul>
            : <p className="helper">No tools registered from sources.</p>}</>}
        {view && servers.length === 0 && <p className="helper">MCP server connections are configured in the deployment environment.</p>}
      </div>
    </div>
    {draft && <form className="tool-source-editor" onSubmit={save}>
      <h3>{draft.updatedAt ? `Edit ${draft.name}` : "Add a tool source"}</h3>
      <div className="tool-source-layout">
        <TextField label="Source name" value={draft.name} pattern="[a-z0-9][a-z0-9_]{0,47}" maxLength={48} required
          readOnly={!!draft.updatedAt} disabled={busy} onChange={name => edit({ name })}
          hint="Lower-case letters, digits and underscores." />
        <SelectField label="Source type" value={draft.kind} disabled={busy || !!draft.updatedAt}
          options={Object.entries(sourceKinds).map(([value, label]) => ({ value, label }))}
          onChange={value => edit({ kind: value as ToolSourceKind, json: sourceJson(value as ToolSourceKind) })} />
      </div>
      {draft.kind === "mcp" ? <>
        <SelectField label="MCP server" value={draft.mcp.server} disabled={busy}
          options={[{ value: "", label: "Choose a server" },
            ...[...new Set([...servers, draft.mcp.server].filter(Boolean))]
              .map(server => ({ value: server, label: server }))]}
          onChange={server => edit({ mcp: { ...draft.mcp, server, tools: [] } })}
          hint="The approved read tools of the server come from the deployment's MCP configuration." />
        <fieldset className="tool-source-options" disabled={busy}>
          <legend>Approved read tools</legend>
          {toolOptions.length ? toolOptions.map(tool => <div key={tool}>
            <Checkbox checked={draft.mcp.tools.includes(tool)}
              label={<>{tool}{!approved.includes(tool) && " (approval removed)"}</>}
              onChange={checked => edit({ mcp: { ...draft.mcp,
                tools: checked ? [...draft.mcp.tools, tool] : draft.mcp.tools.filter(name => name !== tool),
              } })} />
            {draft.mcp.tools.includes(tool) && draft.mcp.roles.includes("adult") && draft.mcp.roles.includes("child") &&
              <Checkbox checked={draft.mcp.tool_roles?.[tool]?.includes("child") === false}
                label="Adults only"
                onChange={checked => {
                  const tool_roles = { ...draft.mcp.tool_roles };
                  if (checked) tool_roles[tool] = ["adult"];
                  else delete tool_roles[tool];
                  edit({ mcp: { ...draft.mcp, tool_roles } });
                }} />}
          </div>)
            : <p className="helper">No approved tools for this server.</p>}
        </fieldset>
        <fieldset className="tool-source-options" disabled={busy}>
          <legend>Caller roles</legend>
          {(["adult", "child"] as const).map(role => <Checkbox key={role} label={capitalised(role)}
            checked={draft.mcp.roles.includes(role)}
            onChange={checked => edit({ mcp: { ...draft.mcp,
              roles: checked ? [...draft.mcp.roles, role] : draft.mcp.roles.filter(name => name !== role),
            } })} />)}
        </fieldset>
      </> : <Field label="Source definition (JSON)">
        <textarea className="source-json" value={draft.json} rows={10} required disabled={busy}
          spellCheck={false} onChange={event => edit({ json: event.target.value })} />
      </Field>}
      <Checkbox label="Enable this source" checked={draft.enabled} disabled={busy}
        onChange={enabled => edit({ enabled })} />
      <div className="button-line">
        <Button type="submit" variant="primary" busy={busy}>Save source</Button>
        <Button variant="secondary" disabled={busy}
          onClick={() => { setDraft(undefined); setProblem(""); }}>Cancel</Button>
      </div>
    </form>}
    {removing && <div className="tool-source-editor">
      <p>Remove {removing.name} and unregister its tools?</p>
      <div className="button-line">
        <Button variant="primary" busy={busy} onClick={() => void remove()}>Remove the source</Button>
        <Button variant="secondary" disabled={busy}
          onClick={() => { setRemoving(undefined); setProblem(""); }}>Cancel</Button>
      </div>
    </div>}
    {notice && <StatusMessage tone="ok">{notice}</StatusMessage>}
    {problem && <StatusMessage tone="error">{problem}</StatusMessage>}
  </Card>;
}
