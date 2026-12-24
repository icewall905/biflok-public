// New agent (UP-64, W2-03): start from a built-in agent to copy, a role, "describe it" or blank;
// fill in the form while the side panels check its tools and let you try it without saving.
import { useMemo, useState } from "react";

import type { PageProps } from "../../../lib/api";
import { problemOf } from "../../../lib/automations";
import { BEE_ID_PATTERN, createBee, formToBeeFields, newBeeId, templateToForm, type Bee, type BeeForm } from "../../../lib/bees";
import { roleName } from "../../../lib/hive-view";
import { navigate, pathFor, useLeaveGuard } from "../../../lib/router";
import { promptFromDescription } from "../../../lib/agent-builder";
import { BeePortrait, Button, Mascot, Page, StatusMessage } from "../../../ui";
import { DraftCheck, TryPanel, usePacks } from "./builder";
import { useBeeOptions } from "./edit";
import { BeeFields } from "./form";

export function NewBeePage({ request, errors }: PageProps) {
  const { catalog, templates, bees, modelRoles } = useBeeOptions(request, errors);
  const packs = usePacks(request, errors);
  const [describe, setDescribe] = useState("");
  const builtins = bees.filter(bee => bee.kind === "builtin" && bee.enabled);
  const [chosen, setChosen] = useState<Bee | null | undefined>(undefined);
  const [form, setForm] = useState<BeeForm | null>(null);
  const [id, setId] = useState("");
  const [idTouched, setIdTouched] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  useLeaveGuard(!!form && !busy && !!form.name);

  const taken = bees.map(bee => bee.id);
  const beeId = idTouched ? id : form ? newBeeId(form.name || "bee", taken) : "";

  function pick(template: Bee | null, job = "") {
    setChosen(template);
    const next = templateToForm(template);
    if (template?.kind === "builtin") { next.avatar = ""; next.tool_pack = template.tool_pack ?? ""; }
    if (job.trim()) { next.description = job.trim().slice(0, 500); next.prompt = promptFromDescription(job); }
    setForm(next);
    setError("");
    requestAnimationFrame(() => document.getElementById("new-bee-form")?.querySelector("input")?.focus());
  }

  const draft = useMemo(() => {
    if (!form || !form.name.trim() || !form.description.trim()) return null;
    const result = formToBeeFields(form, null);
    return result.fields ? { ...result.fields, id: beeId || "draft" } : null;
  }, [form, beeId]);

  async function create() {
    if (!form) return;
    setError("");
    if (!BEE_ID_PATTERN.test(beeId)) { setError("The id must start with a letter and use only a–z, 0–9 and -."); return; }
    if (taken.includes(beeId)) { setError(`There is already a bee called ${beeId}.`); return; }
    const result = formToBeeFields(form, null);
    if (result.error) { setError(result.error); return; }
    setBusy(true);
    try {
      await createBee(request, { ...result.fields, id: beeId });
      navigate(pathFor("hive.bee", { id: beeId }));
    } catch (failure) {
      setError(problemOf(failure));
    } finally {
      setBusy(false);
    }
  }

  return <Page title="New agent" actions={chosen !== undefined && <Button variant="link" onClick={() => { setChosen(undefined); setForm(null); }}>← Choose again</Button>}>
    {chosen === undefined && <>
      <form className="builder-describe" onSubmit={event => { event.preventDefault(); if (describe.trim()) pick(null, describe); }}>
        <label className="field"><span className="field-label">Describe it</span>
          <textarea rows={3} maxLength={500} value={describe} placeholder="An agent that keeps track of what's in the freezer and suggests dinners"
            onChange={event => setDescribe(event.target.value)} />
          <span className="field-hint">Say what it should do in your own words. You can change everything on the next step.</span>
        </label>
        <div className="button-line"><Button variant="primary" type="submit" disabled={!describe.trim()}>Start from this</Button></div>
      </form>
      {builtins.length > 0 && <>
        <h2>Copy a built-in agent</h2>
        <ul className="blueprint-grid" role="list">
          {builtins.map(bee => <li key={bee.id}>
            <button type="button" className="blueprint" onClick={() => pick(bee)}>
              <BeePortrait bee={bee} size={44} />
              <span className="blueprint-title">{bee.name}</span>
              <span className="blueprint-text">{bee.tagline || bee.description}</span>
            </button>
          </li>)}
        </ul>
      </>}
      <h2>Or start from a role</h2>
      <ul className="blueprint-grid" role="list">
        {templates.map(template => <li key={template.id}>
          <button type="button" className="blueprint" onClick={() => pick(template)}>
            <Mascot role={template.mascot} size={44} />
            <span className="blueprint-title">{roleName(template.role)}</span>
            <span className="blueprint-text">{template.description}</span>
          </button>
        </li>)}
        <li>
          <button type="button" className="blueprint describe" onClick={() => pick(null)}>
            <Mascot role="bee" accent="honey" size={44} />
            <span className="blueprint-title">Custom</span>
            <span className="blueprint-text">A blank bee with no tools. You write its prompt.</span>
          </button>
        </li>
      </ul>
    </>}
    {form && <div className="builder-layout"><form id="new-bee-form" className="automation-edit" onSubmit={event => { event.preventDefault(); void create(); }}>
      {chosen && <p className="fine quiet">From the <strong>{roleName(chosen.role)}</strong> template. It starts with the same prompt and tools.</p>}
      <BeeFields form={form} onChange={setForm} catalog={catalog} templatePrompt={chosen?.prompt ?? null} modelRoles={modelRoles}
        packs={packs} beeId={beeId} />
      <label className="field"><span className="field-label">Id</span>
        <input className="mono" value={beeId} maxLength={40} onChange={event => { setIdTouched(true); setId(event.target.value); }} />
        <span className="field-hint">Used in links and by the hive tools. It can&apos;t be changed later.</span>
      </label>
      <div aria-live="polite">{error && <StatusMessage tone="error">{error}</StatusMessage>}</div>
      <div className="button-line">
        <Button variant="primary" type="submit" busy={busy}>Create agent</Button>
      </div>
    </form>
    <aside className="builder-side" aria-label="Check and try">
      <DraftCheck request={request} draft={draft} />
      <TryPanel request={request} target={draft ? { draft } : null} />
    </aside></div>}
  </Page>;
}
