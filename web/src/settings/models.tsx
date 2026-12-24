// Models & runtime: the endpoints that answer, how long one request may take, and the
// background reply timings that used to sit under Conversation.
import { api } from "../lib/api";
import { capitalised } from "../lib/format";
import type { ColonyCapacity, ModelBackend, ThinkingEffort, ModelEndpoints, ModelRoleMap } from "../lib/types";
import { Button, Card, Checkbox, NumberField, SaveBar, SecretField, SelectField, StatusMessage,
  TestResult, TextField, Toggle, useAction, useSettingsForm } from "../ui";
import { type ConversationView, loadConversation, saveConversation } from "./conversation-form";
import { LoadPanel, useLoaded } from "./loaded";
import { useState } from "react";
import { DEFAULT_ROLE_ENDPOINTS, ROLE_ENDPOINT_OPTIONS, roleEndpointsPayload, roleEntries, roleKey } from "./model-roles";

/** What the settings search matches, beyond the section title. */
export const keywords = ["primary model", "fallback model", "endpoint", "api key", "base url",
  "model name", "concurrent streams", "timeout", "thinking", "tool calling", "tool selection",
  "tool decay", "five turns", "model role", "bee endpoint", "role map",
  "background replies", "hold", "handoff", "longest a task may work", "standing task", "watch budget", "output tokens",
  "colony capacity", "colony endpoint", "provider class", "capabilities", "mission budget"];

type StandingTaskLimits = { max_seconds: number; max_output_tokens: number; max_tool_calls: number };
type StandingTaskView = StandingTaskLimits & { updated_at: string | null; updated_by: string | null };
type Overview = {
  models: ModelEndpoints;
  secret_storage: boolean;
  conversation: ConversationView;
  standing_task_limits: StandingTaskView;
};

type EndpointDraft = {
  url: string;
  model: string;
  streams: number | null;
  disableThinking: boolean;
  effort: ThinkingEffort | "";
  key: string;
  removeKey: boolean;
};

type ModelsDraft = {
  /** The saved endpoints, kept so a request only restates what this card changed. */
  saved: ModelEndpoints;
  primary: EndpointDraft;
  fallback: EndpointDraft;
  fallbackMode: ModelEndpoints["fallback_mode"];
  timeout: string;
  tools: string;
  selection: string;
  roles: ModelRoleMap;
  roleName: string;
  roleTarget: "primary" | "fallback";
};

const THINKING_EFFORTS = [
  { value: "", label: "Model default" }, { value: "low", label: "Low" },
  { value: "high", label: "High" }, { value: "xhigh", label: "Extra high" },
];

function toolSelectionLabel(selection: string): string {
  if (selection === "all") return "every tool";
  if (selection === "decay") return "keywords with 5-turn decay";
  return "matched by keywords";
}

function endpointDraft(backend?: ModelBackend | null): EndpointDraft {
  return {
    url: backend?.url ?? "", model: backend?.model ?? "", streams: backend?.stream_override ?? null,
    disableThinking: backend?.disable_thinking ?? false,
    effort: backend?.thinking_effort ?? "", key: "", removeKey: false,
  };
}

function endpointPayload(draft: EndpointDraft) {
  return {
    url: draft.url.trim(), model: draft.model.trim(), max_streams: draft.streams,
    disable_thinking: draft.disableThinking,
    thinking_effort: draft.disableThinking ? null : draft.effort || null, api_key: draft.key, remove_key: draft.removeKey,
  };
}

function draftFrom(models: ModelEndpoints): ModelsDraft {
  return {
    saved: models,
    primary: endpointDraft(models.primary),
    fallback: endpointDraft(models.fallback),
    fallbackMode: models.fallback_mode,
    timeout: String(models.timeout_override ?? ""),
    tools: models.tools_override === null ? "" : String(models.tools_override),
    selection: models.tool_selection_override ?? "",
    roles: roleEntries(models.role_endpoints),
    roleName: "",
    roleTarget: "primary",
  };
}

function modelsPayload(draft: ModelsDraft) {
  const primaryChanged = JSON.stringify(draft.primary) !== JSON.stringify(endpointDraft(draft.saved.primary));
  return {
    primary: draft.saved.primary_overridden || primaryChanged ? endpointPayload(draft.primary) : null,
    fallback_mode: draft.fallbackMode,
    fallback: draft.fallbackMode === "custom" ? endpointPayload(draft.fallback) : null,
    attempt_timeout: draft.timeout ? Number(draft.timeout) : null,
    tools_enabled: draft.tools ? draft.tools === "true" : null,
    tool_selection: draft.selection || null,
    role_endpoints: draft.roles,
  };
}

export function ModelsSettings() {
  const overview = useLoaded(async () => await api<Overview>("/settings"));
  if (overview.problem || !overview.value) {
    return <LoadPanel title="Models" problem={overview.problem} onRetry={overview.reload}
      description="The models Biflok answers with, how long one request may take, and which tools it is offered." />;
  }
  const { models, secret_storage, conversation, standing_task_limits } = overview.value;
  return <>
    <ModelsCard key={JSON.stringify(models.role_endpoints)} models={models} canStoreKey={secret_storage}
      onRestored={overview.reload} />
    <ModelRolesCard models={models} onRestored={overview.reload} />
    {models.colony && <ColonyCapacityCard colony={models.colony} />}
    <BackgroundRepliesCard conversation={conversation} />
    <StandingTaskLimitsCard limits={standing_task_limits} />
  </>;
}

function ModelsCard({ models, canStoreKey, onRestored }: {
  models: ModelEndpoints;
  canStoreKey: boolean;
  onRestored: () => void;
}) {
  const form = useSettingsForm<ModelsDraft>({
    load: async () => draftFrom(models),
    save: async draft => draftFrom(await api<ModelEndpoints>("/settings/models", modelsPayload(draft), "PUT")),
    initial: draftFrom(models),
  });
  const restore = useAction(async () => api<ModelEndpoints>("/settings/models", {}, "PUT"));
  const draft = form.draft;
  const saved = draft.saved;
  const custom = saved.primary_overridden || saved.fallback_mode !== "deployment" ||
    saved.timeout_override !== null || saved.tools_override !== null || saved.tool_selection_override !== null ||
    JSON.stringify(draft.roles) !== JSON.stringify(DEFAULT_ROLE_ENDPOINTS);
  const delegation = saved.primary.max_streams - 1;
  const sameEndpoint = saved.fallback !== null &&
    saved.primary.url.replace(/\/$/, "") === saved.fallback.url.replace(/\/$/, "");

  const editPrimary = (patch: Partial<EndpointDraft>) =>
    form.set(current => ({ ...current, primary: { ...current.primary, ...patch } }));
  const editFallback = (patch: Partial<EndpointDraft>) =>
    form.set(current => ({ ...current, fallback: { ...current.fallback, ...patch } }));

  async function restoreDefaults() {
    const done = await restore.run();
    if (done) onRestored();
  }

  return <Card title="Models" appliesTo="Whole household"
    description="The models Biflok answers with, how long one request may take, and which tools it is offered.">
    <form onSubmit={event => { event.preventDefault(); void form.save(); }}>
      {saved.warning && <StatusMessage tone="warn">{saved.warning}</StatusMessage>}
      <div className="endpoint-grid">
        <div className="endpoint-detail">
          <h3>Primary model</h3>
          <EndpointFields role="primary" backend={saved.primary} draft={draft.primary} editable
            canStoreKey={canStoreKey} onEdit={editPrimary} />
          <ModelProbe role="primary" />
        </div>
        <div className="endpoint-detail">
          <h3>Fallback model</h3>
          <SelectField label="Fallback" value={draft.fallbackMode}
            onChange={fallbackMode => form.set({ fallbackMode: fallbackMode as ModelsDraft["fallbackMode"] })}
            options={[
              { value: "deployment", label: `Use the deployment default${saved.has_deployment_fallback ? "" : " (none)"}` },
              { value: "custom", label: "Set a fallback endpoint" },
              { value: "disabled", label: "Disable the fallback" },
            ]}
            hint="A turn the primary model cannot take is tried on the fallback." />
          {draft.fallbackMode !== "disabled" && <EndpointFields role="fallback" backend={saved.fallback}
            draft={draft.fallback} editable={draft.fallbackMode === "custom"} canStoreKey={canStoreKey}
            onEdit={editFallback} />}
          {saved.fallback && draft.fallbackMode !== "disabled" && <ModelProbe role="fallback" />}
        </div>
      </div>
      {sameEndpoint && <p className="helper">
        Both models share an endpoint, so the lower limit applies to both.
      </p>}
      <p className="helper">{delegation > 0
        ? `The primary endpoint allows up to ${delegation} background ${delegation === 1 ? "agent" : "agents"} per turn.`
        : "Background delegation needs a primary limit of at least 2."}</p>
      <fieldset className="endpoint-runtime">
        <legend>Runtime</legend>
        <TextField label="Request timeout (seconds)" value={draft.timeout} inputMode="decimal"
          placeholder={String(saved.deployment_timeout)}
          onChange={timeout => form.set({ timeout })}
          hint="How long a model request may take before the turn gives up on it." />
        <SelectField label="Tool calling" value={draft.tools}
          onChange={tools => form.set({ tools })}
          options={[
            { value: "", label: `Use the deployment default (${saved.deployment_tools_enabled ? "enabled" : "disabled"})` },
            { value: "true", label: "Enabled" },
            { value: "false", label: "Disabled" },
          ]}
          hint="Off, a reply can only use what the model already knows." />
        <SelectField label="Tools offered each turn" value={draft.selection}
          onChange={selection => form.set({ selection })}
          options={[
            { value: "", label: `Use the deployment default (${toolSelectionLabel(saved.deployment_tool_selection)})` },
            { value: "keywords", label: "Matched by keywords" },
            { value: "decay", label: "Keywords + 5-turn decay" },
            { value: "all", label: "Every tool, fixed order (cache friendly)" },
          ]}
          hint="Decay keeps keyword-matched tools for five more turns. Sending every tool costs more tokens but keeps the prompt cache warm." />
      </fieldset>
      <SaveBar saving={form.saving} dirty={form.dirty} onSave={() => void form.save()} onDiscard={form.discard}
        status={form.status} error={form.error} at={saved.updated_at} by={saved.updated_by}>
        {custom && <Button variant="secondary" busy={restore.busy} onClick={() => void restoreDefaults()}>
          Restore deployment defaults
        </Button>}
      </SaveBar>
      {restore.error && <StatusMessage tone="error">{restore.error}</StatusMessage>}
    </form>
  </Card>;
}

function ModelRolesCard({ models, onRestored }: { models: ModelEndpoints; onRestored: () => void }) {
  const saved = roleEntries(models.role_endpoints);
  const defaults = roleEntries(models.deployment_role_endpoints);
  const [name, setName] = useState("");
  const [target, setTarget] = useState<"primary" | "fallback">("primary");
  const [pending, setPending] = useState<ModelRoleMap | null>(null);
  const save = useAction(async () => {
    const done = await api<ModelEndpoints>("/settings/models",
      roleEndpointsPayload(models, pending ?? saved), "PUT");
    onRestored();
    return done;
  });
  const key = roleKey(name);
  const exists = key !== "" && key in saved;
  const write = (roles: ModelRoleMap) => {
    if (save.busy) return;
    setPending(roles);
    void save.run();
  };
  const assign = (role: string, endpoint: "primary" | "fallback") => write({ ...saved, [role]: endpoint });
  const remove = (role: string) => {
    const next = { ...saved };
    delete next[role];
    write(next);
  };
  const restoreRole = (role: string) => {
    const endpoint = defaults[role];
    if (endpoint) write({ ...saved, [role]: endpoint });
  };
  return <Card title="Model roles" appliesTo="Whole household"
    description="A bee names a model role, and the role names one of the two endpoints above.
      An unknown role answers on the primary endpoint.">
    <fieldset className="endpoint-fields" aria-label="Model roles">
      {Object.entries(saved).sort(([left], [right]) => left.localeCompare(right)).map(([role, endpoint]) => {
        const diff = defaults[role] !== endpoint;
        return <div key={role} className="button-line">
          <SelectField label={role} value={endpoint}
            onChange={value => assign(role, value as "primary" | "fallback")}
            options={ROLE_ENDPOINT_OPTIONS} />
          <Button variant="secondary" busy={save.busy} onClick={() => remove(role)}>Remove</Button>
          {diff && <Button variant="secondary" busy={save.busy} onClick={() => restoreRole(role)}>
            Use the default ({defaults[role]})
          </Button>}
        </div>;
      })}
    </fieldset>
    <fieldset className="endpoint-fields">
      <legend>Add a role</legend>
      <TextField label="Role name" value={name} maxLength={64}
        placeholder="for example mood or background" onChange={setName}
        hint={exists ? "That role is already listed; use its own control to change it." : undefined} />
      <SelectField label="Answers on" value={target}
        onChange={value => setTarget(value as "primary" | "fallback")}
        options={ROLE_ENDPOINT_OPTIONS} />
      <Button variant="secondary" busy={save.busy} disabled={key === "" || exists}
        onClick={() => { assign(key, target); setName(""); }}>Add role</Button>
    </fieldset>
    {save.error && <StatusMessage tone="error">{save.error}</StatusMessage>}
  </Card>;
}

function EndpointFields({ role, backend, draft, editable, canStoreKey, onEdit }: {
  role: "primary" | "fallback";
  backend: ModelBackend | null;
  draft: EndpointDraft;
  editable: boolean;
  canStoreKey: boolean;
  onEdit: (patch: Partial<EndpointDraft>) => void;
}) {
  const name = capitalised(role);
  if (!editable) {
    return backend ? <dl className="settings-facts">
      <div><dt>URL</dt><dd><code>{backend.url}</code></dd></div>
      <div><dt>Model</dt><dd>{backend.model}</dd></div>
      <div><dt>API key</dt><dd>{backend.has_key ? "Stored" : "Not set"}</dd></div>
    </dl> : <p className="helper">No fallback endpoint is set.</p>;
  }
  return <fieldset className="endpoint-fields">
    <TextField label="Base URL" value={draft.url} maxLength={2048} required
      placeholder="https://models.example.com/v1" onChange={url => onEdit({ url })} />
    <TextField label="Model name" value={draft.model} maxLength={256} required
      onChange={model => onEdit({ model })} />
    <NumberField label="Concurrent streams" min={1} max={16} step={1} value={draft.streams}
      placeholder={String(backend?.deployment_max_streams ?? 1)}
      onChange={streams => onEdit({ streams })}
      hint={`${name} requests allowed at once. Active limit ${backend?.max_streams ?? 1}.`} />
    <SecretField label="API key" value={draft.key} stored={!!backend?.has_key} canStore={canStoreKey}
      disabled={draft.removeKey} onChange={key => onEdit({ key })}
      hint="Leave it blank to keep the stored key." />
    {backend?.has_key && <Checkbox label="Remove the stored key" checked={draft.removeKey}
      onChange={removeKey => onEdit({ removeKey, key: "" })} />}
    <Toggle label="Model thinking" checked={!draft.disableThinking}
      onChange={on => onEdit({ disableThinking: !on })}
      hint="Thinking spends tokens before the reply starts; a fast model rarely needs it." />
    {!draft.disableThinking && <SelectField label="Thinking effort" value={draft.effort}
      onChange={effort => onEdit({ effort: effort as EndpointDraft["effort"] })}
      options={THINKING_EFFORTS}
      hint="Sent as reasoning_effort. Higher effort thinks longer and answers later." />}
  </fieldset>;
}

function ModelProbe({ role }: { role: "primary" | "fallback" }) {
  const probe = useAction(async () => api<{ ok: boolean; message: string; latency_ms?: number }>(
    `/settings/models/${role}/probe`, {}));
  return <div className="button-line model-probe">
    <Button variant="secondary" busy={probe.busy} onClick={() => void probe.run()}>
      {`Check the ${role} model`}
    </Button>
    <TestResult result={probe.result && {
      ok: probe.result.ok,
      message: probe.result.message,
      detail: probe.result.latency_ms === undefined ? undefined : ` ${probe.result.latency_ms} ms`,
    }} />
  </div>;
}

/** SOL-14's provider classes, worded for the console; anything else is no approval at all. */
function providerClass(value: string) {
  if (value === "local_approved") return "Local, approved";
  if (value === "public_only_approved") return "Public only, approved";
  return "Unapproved";
}

function ColonyCapacityCard({ colony }: { colony: ColonyCapacity }) {
  const pools = new Map<string, string[]>();
  for (const endpoint of colony.endpoints) {
    pools.set(endpoint.pool, [...(pools.get(endpoint.pool) ?? []), endpoint.role]);
  }
  const budget = colony.mission_budget;
  return <Card title="Colony capacity" appliesTo="Whole household"
    description="The endpoints colony work may use and the ceilings one mission runs under. These are
      configured limits, not current usage.">
    <div className="endpoint-grid">
      {colony.endpoints.map(endpoint => {
        const members = pools.get(endpoint.pool) ?? [endpoint.role];
        const shared = members.length > 1;
        const shares = shared && members[0] !== endpoint.role;
        return <div className="endpoint-detail" key={endpoint.role}>
          <h3>{capitalised(endpoint.role)} endpoint</h3>
          <dl className="settings-facts">
            <div><dt>Pool</dt><dd>{capitalised(endpoint.pool)}</dd></div>
            <div><dt>Streams</dt><dd>{shares
              ? `Shares the ${endpoint.pool} endpoint's capacity`
              : `${endpoint.max_streams} concurrent streams${shared ? ", shared with the other endpoint" : ""}`}</dd></div>
            <div><dt>Provider class</dt><dd>{providerClass(endpoint.privacy_class)}</dd></div>
            <div><dt>Capabilities</dt><dd>{endpoint.capabilities.length
              ? endpoint.capabilities.join(", ") : "None approved"}</dd></div>
          </dl>
        </div>;
      })}
    </div>
    <fieldset className="endpoint-fields">
      <legend>One mission's budget</legend>
      <dl className="settings-facts">
        <div><dt>Model calls</dt><dd>{budget.max_model_calls}</dd></div>
        <div><dt>Tool calls</dt><dd>{budget.max_tool_calls}</dd></div>
        <div><dt>Output tokens</dt><dd>{budget.max_output_tokens}</dd></div>
        <div><dt>Deadline</dt><dd>{budget.deadline_seconds} seconds</dd></div>
      </dl>
    </fieldset>
    <p className="helper">An endpoint whose provider class is not approved carries no colony work.</p>
  </Card>;
}

function BackgroundRepliesCard({ conversation }: { conversation: ConversationView }) {
  const form = useSettingsForm<ConversationView>({
    load: loadConversation,
    save: draft => saveConversation({
      hold_after_seconds: draft.hold_after_seconds,
      acknowledge_after_seconds: draft.acknowledge_after_seconds,
      handoff_after_seconds: draft.handoff_after_seconds,
      background_max_seconds: draft.background_max_seconds,
    }),
    initial: conversation,
    leaveMessage: "You have unsaved background reply settings. Leave them?",
  });
  return <Card title="Background replies" appliesTo="Whole household"
    description="What a person hears while a slow answer is still being worked out, and how long the work may run.">
    <form onSubmit={event => { event.preventDefault(); void form.save(); }}>
      <NumberField label="Say it heard the question after (seconds)" min={0} max={5} step={0.1}
        value={form.draft.acknowledge_after_seconds}
        onChange={acknowledge_after_seconds => form.set({ acknowledge_after_seconds: acknowledge_after_seconds ?? 0 })}
        hint="A voice device says a short line such as “Checking the forecast.” when a look-up takes longer than this. 0 never says it." />
      <NumberField label="First progress message after (seconds)" min={0} max={20} step={0.5}
        value={form.draft.hold_after_seconds}
        onChange={hold_after_seconds => form.set({ hold_after_seconds: hold_after_seconds ?? 0 })}
        hint="What a person hears while the answer is on its way. 0 never says anything." />
      <NumberField label="Say it will come back after (seconds)" min={8} max={24} step={1}
        value={form.draft.handoff_after_seconds}
        onChange={handoff_after_seconds => form.set({ handoff_after_seconds: handoff_after_seconds ?? 20 })}
        hint="A voice device gives up at 25 seconds, so a slower turn is handed off before that." />
      <NumberField label="Longest a task may work (seconds)" min={30} max={1800} step={30}
        value={form.draft.background_max_seconds}
        onChange={background_max_seconds => form.set({ background_max_seconds: background_max_seconds ?? 300 })}
        hint="After this the turn stops and says so." />
      <SaveBar saving={form.saving} dirty={form.dirty} onSave={() => void form.save()} onDiscard={form.discard}
        status={form.status} error={form.error} at={form.draft.updated_at} by={form.draft.updated_by} />
    </form>
  </Card>;
}

function StandingTaskLimitsCard({ limits }: { limits: StandingTaskView }) {
  const form = useSettingsForm<StandingTaskView>({
    load: async () => (await api<Overview>("/settings")).standing_task_limits,
    save: draft => api<StandingTaskView>("/settings/standing-task-limits", {
      max_seconds: draft.max_seconds,
      max_output_tokens: draft.max_output_tokens,
      max_tool_calls: draft.max_tool_calls,
    }, "PUT"),
    initial: limits,
    leaveMessage: "You have unsaved standing task limits. Leave them?",
  });
  return <Card title="Standing task limits" appliesTo="Whole household"
    description="Limits applied each time a scheduled watch runs.">
    <form onSubmit={event => { event.preventDefault(); void form.save(); }}>
      <NumberField label="Run time (seconds)" min={5} max={300} step={1}
        value={form.draft.max_seconds}
        onChange={value => form.set({ max_seconds: value ?? 60 })} />
      <NumberField label="Model output token allowance" min={128} max={32768} step={1}
        value={form.draft.max_output_tokens}
        onChange={value => form.set({ max_output_tokens: value ?? 4096 })}
        hint="Each model request reserves its requested output tokens, including retries." />
      <NumberField label="Tool calls" min={0} max={32} step={1}
        value={form.draft.max_tool_calls}
        onChange={value => form.set({ max_tool_calls: value ?? 6 })}
        hint="A watch can use fewer calls than this limit. Set it to 0 to prevent tool calls." />
      <SaveBar saving={form.saving} dirty={form.dirty} onSave={() => void form.save()} onDiscard={form.discard}
        status={form.status} error={form.error} at={form.draft.updated_at} by={form.draft.updated_by} />
    </form>
  </Card>;
}
