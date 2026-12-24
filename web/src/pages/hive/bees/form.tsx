// The bee form (UP-64), shared by Edit and New: name, mascot, accent, description, three
// skills, prompt (with a reset-to-template diff), model role, tool grants grouped by access
// level, budget and the on/off switch.
import { useState } from "react";

import {
  accessLabel, BEE_ACCENTS, BUDGET_LIMITS, BEE_MASCOTS, BEE_ROLES, COLONY_ROLES, coveredBy, extraGrants, groupTools, MAX_SKILLS,
  promptChanges, type BeeForm, type ToolEntry,
} from "../../../lib/bees";
import type { ToolPack } from "../../../lib/agent-builder";
import { roleName } from "../../../lib/hive-view";
import { PackField } from "./builder";
import { BeePortrait, Button, Mascot, NumberField, searchAvatars, TextField, Toggle } from "../../../ui";

/** Pick a portrait from the avatar library (W2-65). Empty means the agent's built-in default. */
export function AvatarPicker({ beeId, value, onChange }: { beeId: string; value: string; onChange: (id: string) => void }) {
  const [query, setQuery] = useState("");
  const shown = searchAvatars(query);
  return <fieldset className="avatar-picker wide">
    <legend>Portrait</legend>
    <div className="button-line">
      <BeePortrait bee={{ id: beeId || "new-bee", avatar: value || null }} size={64} />
      <label className="field"><span className="field-label">Search portraits</span>
        <input type="search" value={query} placeholder="hat, chef, music…" onChange={event => setQuery(event.target.value)} /></label>
      {value && <Button variant="link" onClick={() => onChange("")}>Use the default</Button>}
    </div>
    <div className="avatar-picker-grid" role="group" aria-label={`${shown.length} portraits`}>
      {shown.map(item => <button type="button" key={item.id} aria-pressed={value === item.id}
        aria-label={item.tags.join(", ")} title={item.tags.join(", ")} onClick={() => onChange(item.id)}>
        <BeePortrait bee={{ id: item.id, avatar: item.id }} size={52} />
      </button>)}
    </div>
  </fieldset>;
}

export function BeeFields({ form, onChange, catalog, templatePrompt, modelRoles, beeId = "", packs = [], pet = false }: {
  form: BeeForm;
  onChange: (form: BeeForm) => void;
  catalog: readonly ToolEntry[];
  /** The brand template's prompt when this bee was seeded from one. */
  templatePrompt?: string | null;
  modelRoles: readonly string[];
  /** Saved bee id, so the portrait preview shows its default. */
  beeId?: string;
  packs?: readonly ToolPack[];
  /** A pet: its role, look and tools are fixed, so those fields are not offered. */
  pet?: boolean;
}) {
  const set = (patch: Partial<BeeForm>) => onChange({ ...form, ...patch });
  const [showReset, setShowReset] = useState(false);
  const [pattern, setPattern] = useState("");
  const extras = extraGrants(form.tool_grants, catalog);
  const toggleGrant = (id: string, on: boolean) =>
    set({ tool_grants: on ? [...form.tool_grants, id] : form.tool_grants.filter(grant => grant !== id) });
  const addPattern = () => {
    const value = pattern.trim();
    if (value && !form.tool_grants.includes(value)) set({ tool_grants: [...form.tool_grants, value] });
    setPattern("");
  };
  const differs = templatePrompt != null && templatePrompt !== form.prompt;

  return <div className="automation-fields">
    <TextField label="Name" value={form.name} onChange={name => set({ name })} required maxLength={120} />
    <label className="field"><span className="field-label">Tagline</span>
      <input value={form.tagline} maxLength={80} placeholder="Food, stock and what to cook" onChange={event => set({ tagline: event.target.value })} />
    </label>
    {!pet && <label className="field"><span className="field-label">Role</span>
      <select value={form.role} onChange={event => set({ role: event.target.value })}>
        {BEE_ROLES.map(role => <option key={role} value={role}>{roleName(role)}</option>)}
      </select>
    </label>}

    {!pet && <fieldset className="mascot-picker wide">
      <legend>Look</legend>
      <div className="mascot-options" role="radiogroup" aria-label="Mascot">
        {BEE_MASCOTS.map(mascot => <label key={mascot} className="mascot-option">
          <input type="radio" name="bee-mascot" value={mascot} checked={form.mascot === mascot} onChange={() => set({ mascot })} />
          <Mascot role={mascot} accent={form.accent} size={48} />
          <span>{mascot === "bee" ? "Plain bee" : roleName(mascot)}</span>
        </label>)}
      </div>
      <div className="accent-options" role="radiogroup" aria-label="Accent">
        {BEE_ACCENTS.map(accent => <label key={accent} className={`accent-option accent-${accent}`}>
          <input type="radio" name="bee-accent" value={accent} checked={form.accent === accent} onChange={() => set({ accent })} />
          <span>{accent.charAt(0).toUpperCase() + accent.slice(1)}</span>
        </label>)}
      </div>
    </fieldset>}

    <AvatarPicker beeId={beeId} value={form.avatar} onChange={avatar => set({ avatar })} />

    <label className="field wide"><span className="field-label">Description</span>
      <input value={form.description} maxLength={500} required onChange={event => set({ description: event.target.value })} />
      <span className="field-hint">One line: what this agent is for.</span>
    </label>
    <fieldset className="skills-picker wide">
      <legend>Skills (up to {MAX_SKILLS})</legend>
      <div className="trigger-row">
        {form.skills.map((skill, index) => <label key={index} className="field">
          <span className="field-label">Skill {index + 1}</span>
          <input value={skill} maxLength={64} onChange={event => set({ skills: form.skills.map((item, at) => at === index ? event.target.value : item) })} />
        </label>)}
      </div>
    </fieldset>

    <div className="field wide">
      <label className="field"><span className="field-label">Prompt</span>
        <textarea rows={10} value={form.prompt} maxLength={12000} onChange={event => set({ prompt: event.target.value })} />
        <span className="field-hint">How the bee thinks and talks. Biflok adds the guardrails and the task itself.</span>
      </label>
      {templatePrompt != null && <div className="button-line prompt-reset">
        {differs
          ? <Button variant="link" aria-expanded={showReset} onClick={() => setShowReset(!showReset)}>
            {showReset ? "Hide the difference from the template" : "Compare with the template"}</Button>
          : <span className="quiet fine">Same as the template.</span>}
      </div>}
      {showReset && differs && <div className="prompt-compare">
        <ol className="prompt-diff" aria-label="Your prompt compared with the template">
          {promptChanges(form.prompt, templatePrompt!).map((line, index) => <li key={index} className={line.kind}>
            <span className="visually-hidden">{line.kind === "add" ? "Yours: " : line.kind === "del" ? "Template: " : ""}</span>
            {line.text || " "}
          </li>)}
        </ol>
        <Button onClick={() => { set({ prompt: templatePrompt! }); setShowReset(false); }}>Reset to template</Button>
      </div>}
    </div>

    <label className="field"><span className="field-label">Model role</span>
      <input list="bee-model-roles" value={form.model_role} onChange={event => set({ model_role: event.target.value })} />
      <datalist id="bee-model-roles">{modelRoles.map(role => <option key={role} value={role} />)}</datalist>
      <span className="field-hint">Which model slot it uses. Settings → Models maps roles to endpoints.</span>
    </label>
    <label className="field"><span className="field-label">Colony role</span>
      <select value={form.colony_role} onChange={event => set({ colony_role: event.target.value })}>
        {COLONY_ROLES.map(role => <option key={role} value={role}>{role ? roleName(role) : "None"}</option>)}
      </select>
    </label>

    {pet && <p className="field-hint wide">A pet keeps its role, look and tools: it may only search, read and post on the board.</p>}
    {!pet && packs.length > 0 && <PackField packs={packs} value={form.tool_pack} onChange={tool_pack => set({ tool_pack })} />}
    {!pet && <fieldset className="tool-picker wide">
      <legend>Tools it may use</legend>
      {groupTools(catalog).map(group => <div key={group.access} className="tool-group">
        <p className="field-label">{accessLabel(group.access)}</p>
        <div className="tool-grid">
          {group.tools.map(tool => {
            const via = coveredBy(form.tool_grants, tool.id);
            return <label key={tool.id} className="tool-option">
              <input type="checkbox" checked={!!via || form.tool_grants.includes(tool.id)} disabled={!!via}
                onChange={event => toggleGrant(tool.id, event.target.checked)} />
              <span><code>{tool.id}</code>{tool.confirmation && <span className="tool-access"> · asks first</span>}
                <span className="field-hint">{via ? `Included by ${via}` : tool.description}</span></span>
            </label>;
          })}
        </div>
      </div>)}
      <div className="grant-patterns">
        <p className="field-label">Groups and other grants</p>
        {extras.length === 0 && <p className="field-hint">None. A group like <code>web.*</code> grants every tool that starts with <code>web.</code></p>}
        <ul className="grant-chips" role="list">
          {extras.map(grant => <li key={grant}><code>{grant}</code>
            <Button variant="link" aria-label={`Remove ${grant}`} onClick={() => toggleGrant(grant, false)}>Remove</Button></li>)}
        </ul>
        <div className="trigger-row">
          <label className="field"><span className="field-label">Add a grant</span>
            <input value={pattern} placeholder="web.*" onChange={event => setPattern(event.target.value)}
              onKeyDown={event => { if (event.key === "Enter") { event.preventDefault(); addPattern(); } }} />
          </label>
          <Button disabled={!pattern.trim()} onClick={addPattern}>Add</Button>
        </div>
      </div>
    </fieldset>}

    <NumberField label="Time limit (seconds)" value={form.budget_seconds} min={BUDGET_LIMITS.seconds[0]} max={BUDGET_LIMITS.seconds[1]}
      onChange={budget_seconds => set({ budget_seconds })}
      hint="A soft limit: past it the bee is told to wrap up and gets a minute more. Empty keeps the household default." />
    <NumberField label="Output tokens at most" value={form.budget_output_tokens} min={BUDGET_LIMITS.output_tokens[0]} max={BUDGET_LIMITS.output_tokens[1]}
      onChange={budget_output_tokens => set({ budget_output_tokens })} hint="Empty keeps the household default." />
    <NumberField label="Tool calls (steps) per run" value={form.budget_tool_calls} min={BUDGET_LIMITS.tool_calls[0]} max={BUDGET_LIMITS.tool_calls[1]}
      onChange={budget_tool_calls => set({ budget_tool_calls })}
      hint="A soft limit: past it the bee is told to finish and may make a few more calls. Empty keeps the household default." />
    <Toggle label="On" checked={form.enabled} onChange={enabled => set({ enabled })} hint="When off, its automations don't run." />
  </div>;
}
