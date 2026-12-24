// Automation Edit tab (UP-63). The form, or the raw definition as JSON under Advanced. Save runs
// the dry-run check first, then writes the smallest patch with base_rev; a 409 shows who changed
// it and offers Reload or the diff, and never overwrites their edit.
import { useEffect, useMemo, useState } from "react";

import type { PageProps } from "../../../lib/api";
import {
  automationToForm, conflictOf, definitionJson, dryRun, formToFields, makeWebhookSecret, minimalPatch,
  parseDefinitionJson, problemOf, updateAutomation, type Automation, type AutomationForm, type Conflict, type DryRun,
} from "../../../lib/automations";
import { relativeTime } from "../../../lib/hive-view";
import { Link, pathFor, useLeaveGuard } from "../../../lib/router";
import { Button, Card, SaveBar, StatusMessage, Toggle } from "../../../ui";
import { AutomationFields, DryRunPreview, useToolCatalog } from "./form";
import { AutomationFrame, beeName, useAutomation, useBees } from "./shared";

const zone = () => Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";

export function AutomationEditPage({ request, errors, id }: PageProps & { id: string }) {
  const bees = useBees(request, errors);
  const catalog = useToolCatalog(request, errors);
  const { automation, missing, reload } = useAutomation(request, errors, id);
  const [form, setForm] = useState<AutomationForm | null>(null);
  const [advanced, setAdvanced] = useState(false);
  const [json, setJson] = useState("");
  const [saving, setSaving] = useState(false);
  const [checking, setChecking] = useState(false);
  const [error, setError] = useState("");
  const [status, setStatus] = useState("");
  const [preview, setPreview] = useState<DryRun | null>(null);
  const [conflict, setConflict] = useState<Conflict | null>(null);
  const now = Date.now();

  const initial = useMemo(() => automation ? automationToForm(automation, zone()) : null, [automation]);
  useEffect(() => {
    if (!initial || !automation) return;
    setForm(initial);
    setJson(definitionJson(automation));
  }, [initial]);

  /** The patch the current form or JSON stands for, or an error sentence. */
  function patchFor(saved: Automation): { patch?: Record<string, unknown>; error?: string } {
    if (advanced) {
      const parsed = parseDefinitionJson(json);
      if (parsed.error) return { error: parsed.error };
      return { patch: minimalPatch(saved, parsed.fields!) as Record<string, unknown> };
    }
    const result = formToFields(form!, saved, saved.slug);
    if (result.error) return { error: result.error };
    return { patch: minimalPatch(saved, result.fields!) as Record<string, unknown> };
  }

  const pending = automation && form ? patchFor(automation) : null;
  const dirty = !!pending && (!!pending.error || Object.keys(pending.patch ?? {}).length > 0);
  useLeaveGuard(dirty && !saving);

  function switchMode(on: boolean) {
    if (!automation || !form) return;
    setError("");
    if (on) {
      const fields = formToFields(form, automation, automation.slug);
      setJson(definitionJson({ ...automation, ...(fields.fields ?? {}) }));
      setAdvanced(true);
      return;
    }
    const parsed = parseDefinitionJson(json);
    if (parsed.error) { setError(`${parsed.error} Fix it before going back to the form.`); return; }
    setForm(automationToForm({ ...automation, ...parsed.fields } as Automation, zone()));
    setAdvanced(false);
  }

  async function check(): Promise<boolean> {
    if (!automation || !pending) return false;
    setError("");
    setStatus("");
    setPreview(null);
    if (pending.error) { setError(pending.error); return false; }
    setChecking(true);
    try {
      setPreview(await dryRun(request, automation.id, pending.patch ?? {}, automation.rev));
      return true;
    } catch (failure) {
      const clash = conflictOf(failure);
      if (clash) setConflict(clash); else setError(problemOf(failure));
      return false;
    } finally {
      setChecking(false);
    }
  }

  async function save() {
    if (!automation || !pending?.patch) return;
    setSaving(true);
    try {
      if (!await check()) return;
      await updateAutomation(request, automation.id, automation.rev, pending.patch);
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

  function discard() {
    if (!automation || !initial) return;
    setForm(initial);
    setJson(definitionJson(automation));
    setError("");
    setPreview(null);
  }

  async function reloadAfterConflict() {
    setConflict(null);
    setPreview(null);
    setError("");
    await reload();
  }

  const who = conflict?.updated_by;
  const whoName = !who ? "someone" : who.author_kind === "bee" ? beeName(bees, who.author_ref ?? "")
    : who.author_kind === "token" ? "an API token" : who.author_ref || "someone";

  return <AutomationFrame automation={automation} missing={missing} tab="edit">
    {automation && form && <form className="automation-edit" onSubmit={event => { event.preventDefault(); void save(); }}>
      {conflict && <div className="conflict-banner" role="alert">
        <p><strong>Changed by {whoName}{who?.created_at ? ` ${relativeTime(who.created_at, now)}` : ""}.</strong>{" "}
          Your edit wasn't saved, so nothing of theirs was lost.</p>
        <div className="button-line">
          <Button variant="primary" onClick={() => void reloadAfterConflict()}>Reload</Button>
          <Link to={pathFor("hive.automation.history", { id: String(automation.id) })} className="secondary">View diff</Link>
        </div>
      </div>}
      <div className="edit-mode">
        <Toggle label="Advanced: edit the definition as JSON" checked={advanced} onChange={switchMode} />
      </div>
      {advanced
        ? <label className="field"><span className="field-label">Definition</span>
          <textarea className="code-area" rows={22} spellCheck={false} value={json} onChange={event => setJson(event.target.value)} />
          <span className="field-hint">Only these fields can change here. The check validates it before saving.</span>
        </label>
        : <AutomationFields request={request} form={form} onChange={setForm} bees={bees} catalog={catalog} slug={automation.slug} />}
      {automation.trigger?.type === "webhook" && <WebhookSecret request={request} id={automation.id} />}
      {preview && <DryRunPreview result={preview} now={now} />}
      <SaveBar saving={saving} dirty={dirty} onSave={() => void save()} onDiscard={discard} status={status} error={error}
        at={automation.updated_at} saveLabel="Check and save">
        <Button busy={checking && !saving} disabled={!dirty || saving} onClick={() => void check()}>Check only</Button>
      </SaveBar>
    </form>}
  </AutomationFrame>;
}

function WebhookSecret({ request, id }: { request: PageProps["request"]; id: number }) {
  const [secret, setSecret] = useState<{ secret: string; path: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function make() {
    setBusy(true);
    setError("");
    try {
      setSecret(await makeWebhookSecret(request, id));
    } catch (failure) {
      setError(problemOf(failure));
    } finally {
      setBusy(false);
    }
  }
  return <Card title="Webhook" description="POST to the URL with the secret in the X-Webhook-Secret header.">
    {secret
      ? <>
        <StatusMessage tone="warn">Copy the secret now. It is stored encrypted and won&apos;t be shown again.</StatusMessage>
        <dl className="facts">
          <div><dt>URL</dt><dd><code>{`${location.origin}${secret.path}`}</code></dd></div>
          <div><dt>Secret</dt><dd><code className="secret-once">{secret.secret}</code></dd></div>
        </dl>
      </>
      : <Button busy={busy} onClick={() => void make()}>Make a secret</Button>}
    {error && <StatusMessage tone="error">{error}</StatusMessage>}
  </Card>;
}
