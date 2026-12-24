// Monitoring › Status: how this Biflok runs, and the read-only facts about the deployment.
import { useCallback, useEffect, useState } from "react";
import { APIError, api } from "../lib/api";
import { date, time } from "../lib/format";
import { Badge, Button, Card, Page, StatusMessage } from "../ui";

type ChannelState = {
  channel: string;
  refusals: number;
  since: string | null;
  last_refusal_at: string | null;
  degraded_until: string | null;
  error: string | null;
};
type RoutingModel = {
  backend: "routing" | "primary";
  model: string;
  hours: number;
  samples: number;
  failures: number;
  p95_ms: number | null;
};
// A routing decision slower than this holds every voice turn noticeably.
const routingSlowMs = 1500;

type Status = {
  release: string;
  schema: string[];
  trace_retention_days: number;
  routing_revision: number;
  tool_loop_enabled: boolean;
  configured_tool_count: number;
  tool_registration_errors: number;
  routing_model?: RoutingModel;
  channels?: { degraded: ChannelState[]; refusing: ChannelState[] };
};

const when = (value: string | null) => value ? date.format(new Date(value)) : "—";
const channelName = (value: string) => value.replace(/^notify\./, "").replaceAll("_", " ");

export type About = {
  release: string;
  timezone: string;
  fast_path_mode: "off" | "shadow" | "active";
  conversation_routing: boolean;
  routing_shadow: boolean;
  tool_rounds: number;
  trace_retention_days: number;
  trace_retain_messages: boolean;
  secure_cookie: boolean;
  has_agent_token: boolean;
  has_curator_url: boolean;
  has_secret_key: boolean;
  mcp_servers: string[];
};

const yes = (value: boolean) => value ? "Yes" : "No";
const isSet = (value: boolean) => value ? "Set" : "Not set";

function Facts({ rows }: { rows: readonly [string, string | number][] }) {
  return <dl className="settings-facts">
    {rows.map(([label, value]) => <div key={label}>
      <dt>{label}</dt>
      <dd>{value}</dd>
    </div>)}
  </dl>;
}

export function StatusPage({ errors }: { errors: (error: unknown) => void }) {
  const [status, setStatus] = useState<Status>();
  const [about, setAbout] = useState<About>();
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
    void Promise.all([api<Status>("/workbench/status"), api<About>("/settings/about")])
      .then(([next, facts]) => {
        if (!active) return;
        setStatus(next);
        setAbout(facts);
      })
      .catch(error => { if (active) report(error); })
      .finally(() => { if (active) setBusy(false); });
    return () => { active = false; };
  }, [nonce, report]);

  return <Page title="Status" actions={
    <Button variant="secondary" busy={busy} onClick={() => setNonce(value => value + 1)}>Refresh</Button>
  }>
    {problem && <StatusMessage tone="error">{problem}</StatusMessage>}

    <Card title="Running now" description="What this Biflok process is serving and how its tools are registered.">
      {status ? <Facts rows={[
        ["Routing revision", status.routing_revision],
        ["Tool loop", yes(status.tool_loop_enabled)],
        ["Configured tools", status.configured_tool_count],
        ["Tool registration errors", status.tool_registration_errors],
        ["Database schema", status.schema.length ? status.schema.join(", ") : "No migration recorded"],
      ]} /> : !problem && <p className="helper" role="status">Reading the process state…</p>}
      {status && status.tool_registration_errors > 0 && <StatusMessage tone="warn">
        {status.tool_registration_errors} {status.tool_registration_errors === 1 ? "tool failed" : "tools failed"} to
        register. Those tools cannot be offered to the model.
      </StatusMessage>}
    </Card>

    <Card title="Notification channels" description="Channels that refused their last messages. A degraded channel
      is skipped until its hour is up, and the next channel in a person's order is used instead."
      actions={status?.channels ? status.channels.degraded.length
        ? <Badge tone="bad">{status.channels.degraded.length} degraded</Badge> : <Badge tone="ok">All delivering</Badge>
        : undefined}>
      {status?.channels ? <>
        {[...status.channels.degraded.map(item => ({ ...item, state: "Degraded" })),
          ...status.channels.refusing.map(item => ({ ...item, state: "Refusing" }))].map(item =>
          <Card as="article" key={item.channel} title={channelName(item.channel)}
            actions={<Badge tone={item.state === "Degraded" ? "bad" : "warn"}>{item.state}</Badge>}>
            <Facts rows={[
              ["Refusals in a row", item.refusals],
              ["Last error", item.error ?? "—"],
              ["Last refused", when(item.last_refusal_at)],
              ["Back in use", item.state === "Degraded" ? when(item.degraded_until) : "Still in use"],
            ]} />
          </Card>)}
        {!status.channels.degraded.length && !status.channels.refusing.length &&
          <p className="helper">Every channel delivered its last messages.</p>}
      </> : !problem && <p className="helper" role="status">Reading the channels…</p>}
    </Card>

    <Card title="Routing model" description="The model that decides whether a voice turn was meant for Mycroft,
      over the last day of turns that asked it.">
      {status?.routing_model ? <>
        <Facts rows={[
          ["Model", status.routing_model.model],
          ["Runs on", status.routing_model.backend === "routing"
            ? "Its own routing endpoint" : "The primary model, shared with conversations"],
          ["Turns that asked it", status.routing_model.samples],
          ["p95 routing time", status.routing_model.p95_ms === null ? "No data" : time(status.routing_model.p95_ms)],
          ["Timed out or unavailable", status.routing_model.failures],
        ]} />
        {status.routing_model.p95_ms !== null && status.routing_model.p95_ms > routingSlowMs &&
          <StatusMessage tone="warn">Routing is slow. {status.routing_model.backend === "primary"
            ? "A small model of its own (BIFLOK_ROUTING_URL) keeps it from queueing behind conversations."
            : "Check the routing endpoint's load."}</StatusMessage>}
      </> : !problem && <p className="helper" role="status">Reading the routing model…</p>}
    </Card>

    <Card title="About" description="Read-only facts about this deployment. Secret values are never shown.">
      {about ? <Facts rows={[
        ["Release", about.release],
        ["Time zone", about.timezone],
        ["Fast path", about.fast_path_mode],
        ["Conversation routing", yes(about.conversation_routing)],
        ["Routing shadow", yes(about.routing_shadow)],
        ["Tool rounds", about.tool_rounds],
        ["Turn history", `${about.trace_retention_days} days`],
        ["Save turn messages", yes(about.trace_retain_messages)],
        ["Secure cookie", yes(about.secure_cookie)],
        ["Agent token", isSet(about.has_agent_token)],
        ["Curator URL", isSet(about.has_curator_url)],
        ["Secret key", isSet(about.has_secret_key)],
        ["MCP servers", about.mcp_servers.length ? about.mcp_servers.join(", ") : "None"],
      ]} /> : !problem && <p className="helper" role="status">Reading the deployment facts…</p>}
    </Card>
  </Page>;
}
