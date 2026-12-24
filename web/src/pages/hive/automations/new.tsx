// New automation (UP-63, with the UP-71 blueprint picker): start from a blueprint and fill in the
// form, or describe it in chat and let the Coordinator create it. Create runs the check first.
import { useEffect, useState } from "react";

import { Chat } from "../../../chat/chat";
import type { PageProps } from "../../../lib/api";
import {
  blueprints as listBlueprints, blueprintToForm, createAutomation, dryRunNew, formToFields, placeholders, problemOf,
  slugify, type AutomationForm, type Blueprint, type DryRun,
} from "../../../lib/automations";
import { HOUSE_STARTERS } from "../../../lib/house-view";
import { navigate, pathFor, useLeaveGuard } from "../../../lib/router";
import { Button, Card, Mascot, Page, StatusMessage } from "../../../ui";
import { AutomationFields, DryRunPreview, useToolCatalog } from "./form";
import { useBees } from "./shared";

const zone = () => Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
const BLUEPRINT_ROLE: Record<string, string> = { watch: "scout", digest: "planner", custom: "worker" };

export function NewAutomationPage({ request, errors }: PageProps) {
  const bees = useBees(request, errors);
  const catalog = useToolCatalog(request, errors);
  const [items, setItems] = useState<Blueprint[] | null>(null);
  const [mode, setMode] = useState<"pick" | "form" | "describe">("pick");
  const [chosen, setChosen] = useState<Blueprint | null>(null);
  const [form, setForm] = useState<AutomationForm | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [preview, setPreview] = useState<DryRun | null>(null);
  const now = Date.now();

  useEffect(() => {
    void listBlueprints(request).then(result => setItems([...(result.blueprints ?? []), ...HOUSE_STARTERS])).catch(errors);
  }, [request]);
  useLeaveGuard(mode === "form" && !busy && !!form && (!!form.title || !!form.instruction));

  function pick(blueprint: Blueprint) {
    setChosen(blueprint);
    setForm(blueprintToForm(blueprint, zone()));
    setPreview(null);
    setError("");
    setMode("form");
    requestAnimationFrame(() => document.getElementById("new-automation-form")?.querySelector("input")?.focus());
  }

  function definition(): Record<string, unknown> | null {
    if (!form) return null;
    const gaps = placeholders(form.instruction);
    if (gaps.length) {
      setError(`Fill in ${gaps.map(gap => `{${gap}}`).join(", ")} in the instruction.`);
      return null;
    }
    const slug = slugify(form.title);
    const result = formToFields(form, null, slug);
    if (result.error) { setError(result.error); return null; }
    return { ...result.fields, slug, kind: chosen?.kind ?? "custom" };
  }

  async function check(): Promise<Record<string, unknown> | null> {
    setError("");
    setPreview(null);
    const body = definition();
    if (!body) return null;
    try {
      setPreview(await dryRunNew(request, body));
      return body;
    } catch (failure) {
      setError(problemOf(failure));
      return null;
    }
  }

  async function create() {
    setBusy(true);
    try {
      const body = await check();
      if (!body) return;
      const created = await createAutomation(request, body);
      navigate(pathFor("hive.automation", { id: String(created.id) }));
    } catch (failure) {
      setError(problemOf(failure));
    } finally {
      setBusy(false);
    }
  }

  return <Page title="New automation"
    actions={mode !== "pick" && <Button variant="link" onClick={() => setMode("pick")}>← Choose again</Button>}>
    {mode === "pick" && <>
      <h2 className="visually-hidden">Blueprints</h2>
      {items === null ? <p className="quiet" role="status">Loading…</p>
        : <ul className="blueprint-grid" role="list">
          {items.map(item => <li key={item.key}>
            <button type="button" className="blueprint" onClick={() => pick(item)}>
              <Mascot role={bees.find(bee => bee.id === item.bee_id)?.role ?? BLUEPRINT_ROLE[item.kind] ?? "worker"} size={44} />
              <span className="blueprint-title">{item.title}</span>
              <span className="blueprint-text">{item.description || item.instruction.replace(/\{([a-z_]+)\}/g, "…")}</span>
            </button>
          </li>)}
          <li>
            <button type="button" className="blueprint describe" onClick={() => setMode("describe")}>
              <Mascot role="coordinator" size={44} />
              <span className="blueprint-title">Describe it</span>
              <span className="blueprint-text">Say what you want in your own words. Biflok sets it up.</span>
            </button>
          </li>
        </ul>}
    </>}
    {mode === "describe" && <Card as="div" className="chat describe-chat">
      <Chat endpoint="/me/chat" placeholder="Every Friday, check … and tell me if …"
        suggestions={["Watch a page for changes every morning", "Search for new flats in my area every day",
          "Tell me when the price of … drops"]}
        empty={<p>Describe the automation. Biflok asks what it needs, shows you the plan and creates it.</p>} />
    </Card>}
    {mode === "form" && form && <form id="new-automation-form" className="automation-edit"
      onSubmit={event => { event.preventDefault(); void create(); }}>
      {chosen && <p className="fine quiet">From the blueprint <strong>{chosen.title}</strong>. Replace any {"{gaps}"} in the instruction.</p>}
      <AutomationFields request={request} form={form} onChange={next => { setForm(next); setPreview(null); }} bees={bees} catalog={catalog}
        slug={slugify(form.title)} />
      {preview && <DryRunPreview result={preview} now={now} />}
      <div aria-live="polite">{error && <StatusMessage tone="error">{error}</StatusMessage>}</div>
      <div className="button-line">
        <Button variant="primary" type="submit" busy={busy}>Check and create</Button>
        <Button disabled={busy} onClick={() => void check()}>Check only</Button>
      </div>
    </form>}
  </Page>;
}
