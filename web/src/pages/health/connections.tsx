// Health › Connections (08 §8.3): one row per connector from GET /health/connections/test, links to
// Connected accounts / settings, and an admin-only webhook section that lists URLs (never tokens)
// and rotates one token shown once. Rotate uses POST /health/webhooks/{name}/rotate.
import { useCallback, useEffect, useState } from "react";

import { APIError, type PageProps, type Request } from "../../lib/api";
import { formatDateTime } from "../../lib/health-view";
import type { ConnectionTestResponse, ConnectionTestResult, HealthWebhook, HealthWebhookRotateResult, HealthWebhooksResponse } from "../../lib/health-types";
import { locale } from "../../lib/locale";
import { Link, pathFor } from "../../lib/router";
import { Badge, Button, Card, ConfirmButton, DataTable, EmptyState, StatusMessage } from "../../ui";
import { CONNECTION_LABELS, healthPath, healthProblemLine } from "./overview";

export const CONNECTORS: readonly (keyof ConnectionTestResponse)[] = ["healthhub", "lifehub_mcp", "home_assistant",
  "pantry", "recipes", "calendar", "weather", "matrix_room"];
export const CONNECTOR_HELP: Record<keyof ConnectionTestResponse, string> = { healthhub: "Required. HealthHub stores your logs, memories and chat note.",
  lifehub_mcp: "Read-only Life Hub metrics, symptoms and medications.",
  home_assistant: "Read-only: Hale reads sensors and calendars; it cannot control devices.",
  pantry: "PantryNanny pantry, shopping list and meal plan.", recipes: "Recipes from PantryNanny / Mealie.",
  calendar: "Calendar (CalDAV or the Home Assistant calendar).", weather: "The household's weather location.",
  matrix_room: "The Matrix room Hale answers health chat in (set on Profile & targets)." };

export type AccountTarget = { to: string; label: string };
export function connectionAccountTarget(key: keyof ConnectionTestResponse): AccountTarget | null {
  const accounts = (kind: string): AccountTarget => ({ to: `/me/accounts?kind=${kind}`, label: "Manage accounts" });
  switch (key) {
    case "healthhub": return accounts("healthhub");
    case "lifehub_mcp": return accounts("lifehub_mcp");
    case "pantry": case "recipes": return accounts("pantrynanny");
    case "calendar": return accounts("caldav");
    case "matrix_room": return { to: "/health/profile", label: "Profile & targets" };
    case "home_assistant": return { to: "/settings/home-assistant", label: "Home Assistant settings" };
    case "weather": return { to: pathFor("me.notifications"), label: "Notifications" };
  }
}

export type ConnectionStateView = { state: "ok" | "failed" | "not_tested"; label: string; tone: "ok" | "bad" | "muted"; text: string };
export function connectionState(result: ConnectionTestResult | null | undefined): ConnectionStateView {
  if (!result) return { state: "not_tested", label: "Not tested", tone: "muted", text: "" };
  const ok = result.ok === true;
  const message = typeof result.message === "string" ? result.message.trim() : "";
  const subject = typeof result.subject === "string" ? result.subject.trim() : "";
  const text = [message || (ok ? "Connected." : "Failed."), subject ? `Subject ${subject}.` : ""].filter(Boolean).join(" ");
  return { state: ok ? "ok" : "failed", label: ok ? "Connected" : "Not connected", tone: ok ? "ok" : "bad", text };
}

/** Never forward a token/secret field from the admin list, even if a future server sent one. */
export function sanitizeWebhooks(payload: unknown): HealthWebhook[] {
  const rows = payload && typeof payload === "object" ? (payload as { webhooks?: unknown }).webhooks : null;
  if (!Array.isArray(rows)) return [];
  const clean: HealthWebhook[] = [];
  for (const raw of rows) {
    if (!raw || typeof raw !== "object") continue;
    const row = raw as Record<string, unknown>;
    const name = typeof row.name === "string" ? row.name : "";
    if (!name) continue;
    clean.push({ name, methods: Array.isArray(row.methods)
      ? row.methods.filter((method): method is string => typeof method === "string") : [],
      path: typeof row.path === "string" ? row.path : "", url: typeof row.url === "string" ? row.url : "",
      configured: row.configured === true, rotated_at: typeof row.rotated_at === "string" ? row.rotated_at : null });
  }
  return clean;
}

export async function loadWebhooks(request: Request): Promise<HealthWebhook[]> {
  return sanitizeWebhooks(await request<HealthWebhooksResponse>("/health/webhooks"));
}

export function rotateWebhook(request: Request, name: string): Promise<HealthWebhookRotateResult> {
  return request<HealthWebhookRotateResult>(`/health/webhooks/${encodeURIComponent(name)}/rotate`, undefined, "POST");
}

export async function copyText(text: string, clipboard?: { writeText?: (value: string) => Promise<void> } | null): Promise<boolean> {
  try {
    const target = clipboard ?? (typeof navigator !== "undefined" ? navigator.clipboard : undefined);
    if (!target || typeof target.writeText !== "function") return false;
    await target.writeText(text); return true;
  } catch { return false; }
}

export type ConnectionsViewProps = { results?: ConnectionTestResponse | null; loading?: boolean; problem?: string;
  testing?: string | null; onRefresh?: () => void; onTest?: (key: Key) => void; admin?: boolean;
  webhooks?: readonly HealthWebhook[]; webhooksLoading?: boolean; webhooksProblem?: string; onReloadWebhooks?: () => void;
  rotated?: HealthWebhookRotateResult | null; rotating?: string | null; rotateProblem?: string;
  onRotate?: (name: string) => void; onDismissToken?: () => void; copied?: string; onCopy?: () => void };
type Key = keyof ConnectionTestResponse;
type ConnectorRow = { key: Key; result: ConnectionTestResult | null };

export function WebhookAdminView({ webhooks = [], loading = false, problem = "", onReloadWebhooks, rotated = null,
  rotating = null, rotateProblem = "", onRotate, onDismissToken, copied = "", onCopy }: ConnectionsViewProps) {
  const loc = locale(), format = { locale: loc.region, timeZone: loc.timezone };
  return <Card title="Webhook administration" description="Inbound HealthHub webhook URLs. Tokens are stored encrypted."
    actions={<Button busy={loading} onClick={onReloadWebhooks}>Refresh</Button>}>
    <p className="helper">Admin only. URLs are safe for the webhook caller; tokens are shown only once when rotated.</p>
    {problem && <StatusMessage tone="error">{problem}</StatusMessage>}
    {rotated && <StatusMessage tone="warn">
      New token for {rotated.name}. Copy it now — it is shown once and cannot be shown again.
      <span className="button-line">
        <input readOnly aria-label={`New token for ${rotated.name}`} value={rotated.token} />
        <Button onClick={onCopy}>Copy token</Button>
        <Button variant="link" onClick={onDismissToken}>Dismiss token</Button>
        {copied && <span className="helper" role="status">{copied}</span>}
      </span>
    </StatusMessage>}
    {rotateProblem && <StatusMessage tone="error">{rotateProblem}</StatusMessage>}
    {loading && webhooks.length === 0 ? <p className="helper" role="status">Loading webhooks…</p>
      : webhooks.length === 0 ? <EmptyState title="No webhooks listed">No health webhooks are configured.</EmptyState>
      : <DataTable rows={webhooks} rowKey={row => row.name} columns={[
        { key: "name", header: "Hook", render: row => <>
          <strong>{row.name}</strong><small className="field-hint">{row.methods.join(", ")} · {row.path}</small></> },
        { key: "url", header: "URL", render: row => <code>{row.url}</code> },
        { key: "configured", header: "Token", render: row => <>
          <Badge tone={row.configured ? "ok" : "muted"}>{row.configured ? "Configured" : "Not configured"}</Badge>
          {row.rotated_at && <small className="field-hint">Rotated {formatDateTime(row.rotated_at, format)}</small>}
        </> },
        { key: "rotate", header: "", align: "end", render: row => <ConfirmButton
          busy={rotating === row.name} disabled={Boolean(rotating) && rotating !== row.name}
          confirmLabel={`Rotate ${row.name} token?`} onConfirm={() => onRotate?.(row.name)}>Rotate token</ConfirmButton> },
      ]} />}
  </Card>;
}

export function ConnectionsView({ results = null, loading = false, problem = "", testing = null,
  onRefresh, onTest, admin = false, ...webhookProps }: ConnectionsViewProps) {
  const rows: ConnectorRow[] = CONNECTORS.map(key => ({ key, result: results?.[key] ?? null }));
  if (loading && !results) return <Card title="Connections"><p className="helper" role="status">Testing connections…</p></Card>;
  return <>
    <Card title="Connections" description="Connection tests for the services Hale uses. Connect or manage accounts under Connected accounts."
      actions={<Button busy={loading} disabled={Boolean(testing)} onClick={onRefresh}>Test connections</Button>}>
      <p className="helper">Home Assistant is read-only in Biflok: Hale reads sensors and calendars and never controls devices.</p>
      {problem && <StatusMessage tone="error">{problem}</StatusMessage>}
      {loading && results && <p className="helper" role="status">Testing connections…</p>}
      {!results && !loading && !problem
        ? <EmptyState title="No connection tests yet">Run a connection test to see each service's state.</EmptyState>
        : <DataTable rows={rows} rowKey={row => row.key} columns={[
          { key: "connector", header: "Connector", render: row => <>
            <strong>{CONNECTION_LABELS[row.key]}</strong>
            <small className="field-hint">{CONNECTOR_HELP[row.key]}</small>
          </> },
          { key: "state", header: "Status", render: row => {
            const state = connectionState(row.result);
            return <><Badge tone={state.tone}>{testing === row.key ? "Testing…" : state.label}</Badge>
              {state.text && <small className="field-hint">{state.text}</small>}</>;
          } },
          { key: "actions", header: "", align: "end", render: row => {
            const target = connectionAccountTarget(row.key);
            return <span className="button-line">
              <Button busy={testing === row.key} disabled={Boolean(testing) && testing !== row.key}
                aria-label={`Test ${CONNECTION_LABELS[row.key]}`} onClick={() => onTest?.(row.key)}>Test</Button>
              {target && <Link to={target.to}>{target.label}</Link>}
            </span>;
          } },
        ]} />}
    </Card>
    {admin && <WebhookAdminView {...webhookProps} admin={admin} />}
  </>;
}

export function HealthConnectionsTab({ request, errors, person, admin = false }: PageProps & { person?: string; admin?: boolean }) {
  const [results, setResults] = useState<ConnectionTestResponse | null>(null);
  const [loading, setLoading] = useState(true), [problem, setProblem] = useState(""), [testing, setTesting] = useState<string | null>(null);
  const [webhooks, setWebhooks] = useState<HealthWebhook[]>([]), [webhooksLoading, setWebhooksLoading] = useState(admin);
  const [webhooksProblem, setWebhooksProblem] = useState("");
  const [rotating, setRotating] = useState<string | null>(null), [rotateProblem, setRotateProblem] = useState("");
  const [rotated, setRotated] = useState<HealthWebhookRotateResult | null>(null), [copied, setCopied] = useState("");

  const loadConnections = useCallback(async (key?: string) => {
    if (key) setTesting(key); else setLoading(true);
    setProblem("");
    try { setResults(await request<ConnectionTestResponse>(healthPath(person, "/health/connections/test"))); }
    catch (error) {
      if (error instanceof APIError && error.status === 401) errors(error);
      setProblem(healthProblemLine(error));
    } finally { setTesting(null); setLoading(false); }
  }, [request, errors, person]);

  const loadWebhookList = useCallback(async () => {
    if (!admin) return;
    setWebhooksLoading(true); setWebhooksProblem(""); setRotated(null); setCopied("");
    try { setWebhooks(await loadWebhooks(request)); }
    catch (error) {
      if (error instanceof APIError && error.status === 401) errors(error);
      setWebhooksProblem(healthProblemLine(error));
    } finally { setWebhooksLoading(false); }
  }, [admin, request, errors]);

  useEffect(() => { void loadConnections(); if (admin) void loadWebhookList(); }, [loadConnections, loadWebhookList, admin]);

  async function rotate(name: string) {
    if (rotating) return;
    setRotating(name); setRotateProblem(""); setRotated(null); setCopied("");
    try {
      const result = await rotateWebhook(request, name);
      setRotated(result);
      setWebhooks(rows => rows.map(row => row.name === name
        ? { ...row, configured: true, rotated_at: result.rotated_at, url: result.url || row.url, path: result.path || row.path } : row));
    } catch (error) {
      if (error instanceof APIError && error.status === 401) errors(error);
      setRotateProblem(healthProblemLine(error));
    } finally { setRotating(null); }
  }

  async function copy() {
    if (!rotated) return;
    setCopied(await copyText(rotated.token) ? "Copied." : "Copy failed — select the token and copy it manually.");
  }

  return <ConnectionsView results={results} loading={loading} problem={problem} testing={testing}
    onRefresh={() => void loadConnections()} onTest={key => void loadConnections(key)}
    admin={admin} webhooks={webhooks} webhooksLoading={webhooksLoading} webhooksProblem={webhooksProblem}
    onReloadWebhooks={() => void loadWebhookList()} rotated={rotated} rotating={rotating} rotateProblem={rotateProblem}
    onRotate={name => void rotate(name)} onDismissToken={() => { setRotated(null); setCopied(""); }}
    copied={copied} onCopy={() => void copy()} />;
}
