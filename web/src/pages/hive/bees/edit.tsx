// Bee Edit tab (UP-64). Saves the smallest patch with base_rev; a 409 says who changed the bee
// and offers Reload or the diff instead of overwriting.
import { useEffect, useMemo, useState } from "react";

import type { PageProps } from "../../../lib/api";
import { conflictOf, problemOf, type Conflict } from "../../../lib/automations";
import { beeTemplates, beeToForm, formToBeeFields, listAllBees, minimalBeePatch, updateBee, type Bee, type BeeForm } from "../../../lib/bees";
import { relativeTime } from "../../../lib/hive-view";
import { Link, pathFor, useLeaveGuard } from "../../../lib/router";
import { Button, ConfirmButton, SaveBar } from "../../../ui";
import { resetAgent } from "../../../lib/agent-builder";
import { TryPanel, usePacks } from "./builder";
import { useToolCatalog } from "../automations/form";
import { BeeFields } from "./form";
import { BeeFrame, useBee } from "./shared";

export function useBeeOptions(request: PageProps["request"], errors: PageProps["errors"]) {
  const catalog = useToolCatalog(request, errors);
  const [templates, setTemplates] = useState<Bee[]>([]);
  const [bees, setBees] = useState<Bee[]>([]);
  useEffect(() => {
    void beeTemplates(request).then(result => setTemplates(result.templates ?? [])).catch(errors);
    void listAllBees(request).then(result => setBees(result.bees ?? [])).catch(errors);
  }, [request]);
  const modelRoles = useMemo(() => [...new Set(["primary", "fallback", ...bees.map(bee => bee.model_role),
    ...templates.map(item => item.model_role)].filter(Boolean))], [bees, templates]);
  return { catalog, templates, bees, modelRoles };
}

export function BeeEditPage({ request, errors, id }: PageProps & { id: string }) {
  const { bee, missing, reload } = useBee(request, errors, id);
  const { catalog, templates, bees, modelRoles } = useBeeOptions(request, errors);
  const packs = usePacks(request, errors);
  const [resetting, setResetting] = useState(false);
  const [form, setForm] = useState<BeeForm | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [status, setStatus] = useState("");
  const [conflict, setConflict] = useState<Conflict | null>(null);
  const now = Date.now();

  const initial = useMemo(() => bee ? beeToForm(bee) : null, [bee]);
  useEffect(() => { if (initial) setForm(initial); }, [initial]);

  const pending = bee && form ? formToBeeFields(form, bee) : null;
  const patch = bee && pending?.fields ? minimalBeePatch(bee, pending.fields) : {};
  const dirty = !!pending && (!!pending.error || Object.keys(patch).length > 0);
  useLeaveGuard(dirty && !saving);
  const template = templates.find(item => item.id === (bee?.seeded_from ?? ""));

  async function save() {
    if (!bee || !pending) return;
    setError("");
    setStatus("");
    if (pending.error) { setError(pending.error); return; }
    setSaving(true);
    try {
      await updateBee(request, bee.id, bee.rev, patch as Record<string, unknown>);
      setStatus("Saved.");
      setConflict(null);
      await reload();
    } catch (failure) {
      const clash = conflictOf(failure);
      if (clash) setConflict(clash); else setError(problemOf(failure));
    } finally {
      setSaving(false);
    }
  }

  async function reset() {
    if (!bee) return;
    setError("");
    setResetting(true);
    try {
      await resetAgent(request, bee.id, bee.rev);
      setStatus("Back to the built-in version. The old one is in History.");
      await reload();
    } catch (failure) {
      const clash = conflictOf(failure);
      if (clash) setConflict(clash); else setError(problemOf(failure));
    } finally {
      setResetting(false);
    }
  }

  const who = conflict?.updated_by;
  const whoName = !who ? "someone" : who.author_kind === "bee" ? bees.find(item => item.id === who.author_ref)?.name ?? who.author_ref
    : who.author_kind === "token" ? "an API token" : who.author_ref || "someone";

  return <BeeFrame bee={bee} missing={missing} tab="edit">
    {bee && form && <form className="automation-edit" onSubmit={event => { event.preventDefault(); void save(); }}>
      {conflict && <div className="conflict-banner" role="alert">
        <p><strong>Changed by {whoName}{who?.created_at ? ` ${relativeTime(who.created_at, now)}` : ""}.</strong>{" "}
          Your edit wasn&apos;t saved, so nothing of theirs was lost.</p>
        <div className="button-line">
          <Button variant="primary" onClick={() => { setConflict(null); void reload(); }}>Reload</Button>
          <Link to={pathFor("hive.bee.history", { id })} className="secondary">View diff</Link>
        </div>
      </div>}
      <BeeFields form={form} onChange={setForm} catalog={catalog} templatePrompt={template?.prompt ?? null} modelRoles={modelRoles}
        beeId={bee?.id ?? ""} packs={packs} pet={bee.kind === "pet"} />
      <SaveBar saving={saving} dirty={dirty} onSave={() => void save()} onDiscard={() => { setForm(initial); setError(""); }}
        status={status} error={error} at={bee.updated_at} />
      {bee.kind === "builtin" && <div className="button-line">
        <ConfirmButton busy={resetting} onConfirm={() => void reset()}
          variant="secondary" confirmLabel="Yes, reset it">Reset to built-in</ConfirmButton>
      </div>}
    </form>}
    {bee && <TryPanel request={request} target={{ bee: bee.id }} />}
  </BeeFrame>;
}
