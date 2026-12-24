// Health › Principles (08 §8.3): active set (order, strictness, note, ≤6), library (read-only
// built-ins, custom CRUD, duplicate) and draft-from-document (a validated draft, never saved).
import { useCallback, useEffect, useState } from "react";

import { APIError, type PageProps, type Request } from "../../lib/api";
import { conflictMessage, errorMessage, isConflict } from "../../lib/health-view";
import type {
  ActivePrincipleInput, ApiValidationIssue, DeleteResult, HealthDocument, HealthPrinciple,
  PersonPrinciple, PrincipleCategory, PrincipleCreate, PrincipleDraft, PrincipleRule,
  PrincipleSource, PrinciplesResponse, RuleKind, Strictness,
} from "../../lib/health-types";
import { Link, useLeaveGuard } from "../../lib/router";
import {
  Badge, Button, Card, ConfirmButton, EmptyState, Field, SaveBar, SelectField, StatusMessage, TextField,
} from "../../ui";
import { healthPath, healthProblemLine } from "./overview";

const humanise = (text: string): string => {
  const value = text.replace(/[_-]+/g, " ").trim();
  return value ? value.charAt(0).toUpperCase() + value.slice(1) : "";
};
export const PRINCIPLE_MAX_ACTIVE = 6;
export const PRINCIPLE_MAX_RULES = 30;
export const PRINCIPLE_CATEGORIES: readonly PrincipleCategory[] = [
  "diet", "training", "sleep", "heart", "gut", "metabolic", "mindset", "other",
];
export const RULE_KINDS: readonly RuleKind[] = ["do", "avoid", "target", "measure"];
const CATEGORY_OPTIONS = PRINCIPLE_CATEGORIES.map(value => ({ value, label: humanise(value) }));
const STRICTNESS_OPTIONS = [{ value: "firm", label: "Firm" }, { value: "guide", label: "Guide" }];

export type PrincipleTargetDraft = { key: string; value: number | null };
export type PrincipleSourceDraft = { title: string; url: string; document_id: number | null };
export type PrincipleForm = {
  title: string; summary: string; category: PrincipleCategory; rules: PrincipleRule[];
  targets: PrincipleTargetDraft[]; sources: PrincipleSourceDraft[];
};
export type PrincipleFormErrors = Partial<Record<
  "title" | "summary" | "category" | "rules" | "targets" | "sources" | "general", string
>>;
export type ActivePrincipleDraft = { principle_id: string; strictness: Strictness; note: string };
export type PrincipleEditing =
  | { mode: "create"; baseline: PrincipleForm }
  | { mode: "edit"; id: string; rev: number; baseline: PrincipleForm };
export type EditorState = {
  mode: "create" | "edit"; id?: string; rev?: number; baseline: PrincipleForm; form: PrincipleForm;
  draftTitle?: string;
};
export type PrincipleSaveResult =
  | { ok: true; principle: HealthPrinciple; status: string }
  | { ok: false; error: unknown; message: string; errors: PrincipleFormErrors; conflict?: boolean;
      draft?: PrincipleForm; baseline?: PrincipleForm; rev?: number };
export type PrinciplesLoad = {
  principles?: PrinciplesResponse; documents: HealthDocument[]; documentsProblem: string; problem: string;
};

export function emptyPrincipleForm(): PrincipleForm {
  return { title: "", summary: "", category: "diet", rules: [], targets: [], sources: [] };
}
export function principleFormFrom(principle: {
  title: string; summary?: string; category: PrincipleCategory; rules?: readonly PrincipleRule[];
  targets?: Record<string, number>; sources?: readonly { title: string; url?: string | null; document_id?: number | null }[];
}): PrincipleForm {
  return {
    title: principle.title, summary: principle.summary ?? "", category: principle.category,
    rules: (principle.rules ?? []).map(rule => ({ ...rule })),
    targets: Object.entries(principle.targets ?? {}).map(([key, value]) => ({ key, value })),
    sources: (principle.sources ?? []).map(source => ({
      title: source.title, url: source.url ?? "",
      document_id: typeof source.document_id === "number" ? source.document_id : null,
    })),
  };
}
export function nextRuleId(rules: readonly PrincipleRule[]): string {
  const used = new Set(rules.map(rule => rule.id));
  let index = rules.length + 1;
  while (used.has(`rule-${index}`)) index += 1;
  return `rule-${index}`;
}
export function validatePrincipleForm(form: PrincipleForm): { errors: PrincipleFormErrors; body?: PrincipleCreate } {
  const errors: PrincipleFormErrors = {}, title = form.title.trim(), summary = form.summary.trim();
  if (!title) errors.title = "Title is required.";
  else if (title.length > 80) errors.title = "Title must be 80 characters or fewer.";
  if (summary.length > 400) errors.summary = "Summary must be 400 characters or fewer.";
  if (!PRINCIPLE_CATEGORIES.includes(form.category)) errors.category = "Choose a category.";
  if (form.rules.length > PRINCIPLE_MAX_RULES) errors.rules = `At most ${PRINCIPLE_MAX_RULES} rules.`;
  else {
    for (const [index, rule] of form.rules.entries()) {
      const id = rule.id.trim(), text = rule.text.trim();
      if (!id || id.length > 64) { errors.rules = `Rule ${index + 1} needs an id of 1–64 characters.`; break; }
      if (!text || text.length > 300) { errors.rules = `Rule ${index + 1} needs text of 1–300 characters.`; break; }
      if (!RULE_KINDS.includes(rule.kind)) { errors.rules = `Rule ${index + 1} needs a kind.`; break; }
      if (!Number.isInteger(rule.weight) || rule.weight < 1 || rule.weight > 3) {
        errors.rules = `Rule ${index + 1} weight must be 1, 2 or 3.`; break;
      }
    }
  }
  const targets: Record<string, number> = {};
  for (const [index, row] of form.targets.entries()) {
    const key = row.key.trim();
    if (!key) { errors.targets = `Target ${index + 1} needs a key.`; break; }
    if (row.value === null || !Number.isFinite(row.value)) {
      errors.targets = "Target values must be finite numbers."; break;
    }
    targets[key] = row.value;
  }
  const sources: PrincipleSource[] = [];
  for (const [index, source] of form.sources.entries()) {
    const sourceTitle = source.title.trim(), url = source.url.trim();
    if (!sourceTitle || sourceTitle.length > 200) {
      errors.sources = `Source ${index + 1} needs a title of 1–200 characters.`; break;
    }
    if (url.length > 500) { errors.sources = `Source ${index + 1} URL must be 500 characters or fewer.`; break; }
    sources.push({ title: sourceTitle, url: url || null, ...(source.document_id !== null ? { document_id: source.document_id } : {}) });
  }
  if (Object.keys(errors).length) return { errors };
  return {
    errors,
    body: {
      title, summary, category: form.category,
      rules: form.rules.map(rule => ({ ...rule, id: rule.id.trim(), text: rule.text.trim() })), targets, sources,
    },
  };
}

export function activeFromServer(active: readonly PersonPrinciple[] | null | undefined): ActivePrincipleDraft[] {
  return [...(active ?? [])]
    .sort((a, b) => a.position - b.position || a.principle_id.localeCompare(b.principle_id))
    .map(item => ({ principle_id: item.principle_id, strictness: item.strictness === "guide" ? "guide" : "firm", note: item.note ?? "" }));
}
export const activeDirty = (baseline: readonly ActivePrincipleDraft[], draft: readonly ActivePrincipleDraft[]): boolean =>
  JSON.stringify(baseline) !== JSON.stringify(draft);
export function validateActiveDraft(draft: readonly ActivePrincipleDraft[]): string {
  if (draft.length > PRINCIPLE_MAX_ACTIVE) return `At most ${PRINCIPLE_MAX_ACTIVE} active principles.`;
  if (new Set(draft.map(item => item.principle_id)).size !== draft.length) return "A principle may appear only once in the active set.";
  if (draft.some(item => item.note.length > 300)) return "Active notes must be 300 characters or fewer.";
  if (draft.some(item => item.strictness !== "firm" && item.strictness !== "guide")) return "Choose firm or guide strictness.";
  return "";
}
export const activePayload = (draft: readonly ActivePrincipleDraft[]): ActivePrincipleInput[] =>
  draft.map((item, index) => ({ principle_id: item.principle_id, position: index, strictness: item.strictness, note: item.note.trim() }));
export function moveActive(draft: readonly ActivePrincipleDraft[], index: number, delta: number): ActivePrincipleDraft[] {
  const next = index + delta;
  if (index < 0 || index >= draft.length || next < 0 || next >= draft.length) return [...draft];
  const copy = [...draft];
  [copy[index], copy[next]] = [copy[next], copy[index]];
  return copy;
}

const PRINCIPLE_FIELDS = ["title", "summary", "category", "rules", "targets", "sources"] as const;
export function mapPrincipleProblem(error: unknown): PrincipleFormErrors {
  const errors: PrincipleFormErrors = {}, message = errorMessage(error);
  const detail = error instanceof APIError && Array.isArray(error.detail) ? error.detail as ApiValidationIssue[] : [];
  for (const issue of detail) {
    const loc = Array.isArray(issue.loc) ? issue.loc.map(String) : [];
    const field = loc.find(part => (PRINCIPLE_FIELDS as readonly string[]).includes(part));
    if (field && !errors[field as typeof PRINCIPLE_FIELDS[number]]) errors[field as typeof PRINCIPLE_FIELDS[number]] = issue.msg ?? message;
  }
  if (!Object.keys(errors).length) {
    const lower = message.toLowerCase();
    if (/target/.test(lower)) errors.targets = message;
    else if (/rule/.test(lower)) errors.rules = message;
    else if (/source/.test(lower)) errors.sources = message;
    else if (/summary/.test(lower)) errors.summary = message;
    else if (/category/.test(lower)) errors.category = message;
    else if (/title/.test(lower)) errors.title = message;
    else if (!isConflict(error)) errors.general = message;
  }
  return errors;
}
export const principleProblemText = (error: unknown): string =>
  isConflict(error) ? conflictMessage(error) : healthProblemLine(error);

export function mergePrincipleConflict(baseline: PrincipleForm, draft: PrincipleForm, latest: HealthPrinciple): {
  draft: PrincipleForm; baseline: PrincipleForm; rev: number;
} {
  const next = principleFormFrom(latest), merged = principleFormFrom(latest);
  for (const key of PRINCIPLE_FIELDS) {
    if (JSON.stringify(draft[key]) !== JSON.stringify(baseline[key])) (merged as unknown as Record<string, unknown>)[key] = draft[key];
  }
  return { draft: merged, baseline: next, rev: latest.rev };
}
export async function savePrincipleDraft({ request, person, editing, form }: {
  request: Request; person?: string | null; editing: PrincipleEditing; form: PrincipleForm;
}): Promise<PrincipleSaveResult> {
  const checked = validatePrincipleForm(form);
  if (!checked.body) return { ok: false, error: null, message: "Check the highlighted fields.", errors: checked.errors };
  try {
    if (editing.mode === "create") {
      const principle = await request<HealthPrinciple>(healthPath(person, "/health/principles"), checked.body, "POST");
      return { ok: true, principle, status: "Saved custom principle." };
    }
    const principle = await request<HealthPrinciple>(
      healthPath(person, `/health/principles/${encodeURIComponent(editing.id)}`), { rev: editing.rev, ...checked.body }, "PUT");
    return { ok: true, principle, status: "Saved principle." };
  } catch (error) {
    const message = principleProblemText(error), errors = mapPrincipleProblem(error);
    if (!isConflict(error) || editing.mode !== "edit") return { ok: false, error, message, errors, conflict: false };
    try {
      const latest = (await fetchPrinciples(request, person)).library.find(item => item.id === editing.id);
      if (!latest) return { ok: false, error, message, errors, conflict: true };
      const merged = mergePrincipleConflict(editing.baseline, form, latest);
      return { ok: false, error, message, errors, conflict: true, ...merged };
    } catch { return { ok: false, error, message, errors, conflict: true }; }
  }
}
export async function fetchPrinciples(request: Request, person?: string | null): Promise<PrinciplesResponse> {
  const value = await request<PrinciplesResponse>(healthPath(person, "/health/principles"));
  return {
    library: Array.isArray(value?.library) ? value.library : [],
    active: Array.isArray(value?.active) ? value.active : [],
  };
}
export const saveActivePrinciples = async (request: Request, person: string | null | undefined, draft: readonly ActivePrincipleDraft[]): Promise<PersonPrinciple[]> => {
  const problem = validateActiveDraft(draft);
  if (problem) throw new APIError(422, problem);
  return request<PersonPrinciple[]>(healthPath(person, "/health/principles/active"), activePayload(draft), "PUT");
};
export const deletePrinciple = (request: Request, person: string | null | undefined, id: string): Promise<DeleteResult<string>> =>
  request<DeleteResult<string>>(healthPath(person, `/health/principles/${encodeURIComponent(id)}`), undefined, "DELETE");
export const duplicatePrinciple = (request: Request, person: string | null | undefined, id: string): Promise<HealthPrinciple> =>
  request<HealthPrinciple>(healthPath(person, `/health/principles/${encodeURIComponent(id)}/duplicate`), undefined, "POST");
export const draftPrincipleFromDocument = (request: Request, person: string | null | undefined, documentId: number): Promise<PrincipleDraft> =>
  request<PrincipleDraft>(healthPath(person, "/health/principles/draft-from-document"), { document_id: documentId }, "POST");
export async function loadPrinciplesTabData(request: Request, person?: string | null, errors?: (error: unknown) => void): Promise<PrinciplesLoad> {
  const [principles, documents] = await Promise.allSettled([
    fetchPrinciples(request, person),
    request<HealthDocument[]>(healthPath(person, "/health/documents")),
  ]);
  const report = (error: unknown) => { if (error instanceof APIError && error.status === 401) errors?.(error); };
  if (principles.status === "rejected") report(principles.reason);
  if (documents.status === "rejected") report(documents.reason);
  return {
    principles: principles.status === "fulfilled" ? principles.value : undefined,
    documents: documents.status === "fulfilled" && Array.isArray(documents.value) ? documents.value : [],
    documentsProblem: documents.status === "rejected" ? principleProblemText(documents.reason) : "",
    problem: principles.status === "rejected" ? principleProblemText(principles.reason) : "",
  };
}

export type PrinciplesViewProps = {
  library: readonly HealthPrinciple[]; active: readonly ActivePrincipleDraft[]; baseline: readonly ActivePrincipleDraft[];
  documents: readonly HealthDocument[]; myDataHref: string; loaded?: boolean; loading?: boolean;
  problem?: string; libraryProblem?: string; notice?: string; status?: string; activeError?: string;
  savingActive?: boolean; busyId?: string | null; documentId?: string; drafting?: boolean; draftProblem?: string;
  editor?: EditorState | null; editorErrors?: PrincipleFormErrors; editorNotice?: string; editorStatus?: string;
  savingEditor?: boolean; onRefresh?: () => void; onSaveActive?: () => void; onDiscardActive?: () => void;
  onMove?: (index: number, delta: number) => void; onRemove?: (principleId: string) => void;
  onStrictness?: (index: number, value: Strictness) => void; onNote?: (index: number, value: string) => void;
  onActivate?: (principleId: string) => void; onEdit?: (principle: HealthPrinciple) => void;
  onDuplicate?: (principleId: string) => void; onDelete?: (principleId: string) => void; onAdd?: () => void;
  onDocument?: (value: string) => void; onDraft?: () => void; onForm?: (form: PrincipleForm) => void;
  onSaveEditor?: () => void; onCancelEditor?: () => void;
};

export function PrinciplesView(props: PrinciplesViewProps) {
  const {
    library, active, baseline, documents, myDataHref, loaded = true, loading = false, problem = "",
    libraryProblem = "", notice = "", status = "", activeError = "", savingActive = false, busyId = null,
    documentId = "", drafting = false, draftProblem = "", editor = null, editorErrors = {}, editorNotice = "",
    editorStatus = "", savingEditor = false,
  } = props;
  if (loading && !loaded) return <Card title="Principles"><p className="helper" role="status">Loading principles…</p></Card>;
  if (!loaded) return <Card title="Principles"><StatusMessage tone="error">
    Could not load principles: {problem} {props.onRefresh && <Button onClick={props.onRefresh}>Try again</Button>}
  </StatusMessage></Card>;
  const byId = new Map(library.map(item => [item.id, item])), form = editor?.form, errors = editorErrors;
  const updateForm = (patch: Partial<PrincipleForm>) => { if (form) props.onForm?.({ ...form, ...patch }); };
  const updateRule = (index: number, patch: Partial<PrincipleRule>) => {
    if (form) updateForm({ rules: form.rules.map((rule, i) => i === index ? { ...rule, ...patch } : rule) });
  };
  const updateTarget = (index: number, patch: Partial<PrincipleTargetDraft>) => {
    if (form) updateForm({ targets: form.targets.map((row, i) => i === index ? { ...row, ...patch } : row) });
  };
  const updateSource = (index: number, patch: Partial<PrincipleSourceDraft>) => {
    if (form) updateForm({ sources: form.sources.map((row, i) => i === index ? { ...row, ...patch } : row) });
  };
  return <>
    {notice && <StatusMessage tone="warn">{notice}</StatusMessage>}
    {status && <StatusMessage tone="ok">{status}</StatusMessage>}
    {problem && <StatusMessage tone="error">{problem}</StatusMessage>}

    <Card title="Active principles" description={`Up to ${PRINCIPLE_MAX_ACTIVE} principles Hale follows, in order. Strictness and a personal note guide how Hale applies them.`}>
      {activeError && <StatusMessage tone="error">{activeError}</StatusMessage>}
      {active.length === 0
        ? <EmptyState title="No active principles">Activate one from the library below, or save an empty set.</EmptyState>
        : <ol>{active.map((item, index) => {
          const principle = byId.get(item.principle_id), title = principle?.title ?? item.principle_id;
          return <li key={item.principle_id}>
            <strong>{title}</strong> <Badge>{principle ? humanise(principle.category) : "Missing"}</Badge>
            <SelectField label={`Strictness for ${title}`} value={item.strictness} options={STRICTNESS_OPTIONS}
              disabled={savingActive} onChange={value => props.onStrictness?.(index, value as Strictness)} />
            <TextField label={`Personal note for ${title}`} value={item.note} maxLength={300} disabled={savingActive}
              onChange={value => props.onNote?.(index, value)} />
            <span className="button-line">
              <Button aria-label={`Move ${title} up`} disabled={index === 0 || savingActive} onClick={() => props.onMove?.(index, -1)}>Up</Button>
              <Button aria-label={`Move ${title} down`} disabled={index === active.length - 1 || savingActive} onClick={() => props.onMove?.(index, 1)}>Down</Button>
              <Button variant="danger" aria-label={`Remove ${title} from active`} disabled={savingActive}
                onClick={() => props.onRemove?.(item.principle_id)}>Deactivate</Button>
            </span>
          </li>;
        })}</ol>}
      <SaveBar saving={savingActive} dirty={activeDirty(baseline, active)} onSave={() => props.onSaveActive?.()}
        onDiscard={() => props.onDiscardActive?.()} />
    </Card>

    <Card title="Principle library" description="Built-in packs are read-only; duplicate one to adapt it."
      actions={<span className="button-line">
        <Button busy={loading} onClick={() => props.onRefresh?.()}>Refresh</Button>
        <Button variant="primary" onClick={() => props.onAdd?.()}>Add custom principle</Button>
      </span>}>
      {libraryProblem && <StatusMessage tone="error">{libraryProblem}</StatusMessage>}
      {library.length === 0
        ? <EmptyState title="No principles in the library">Add a custom principle or refresh to load the built-in packs.</EmptyState>
        : <ul>{library.map(principle => {
          const activeItem = active.some(item => item.principle_id === principle.id), builtin = principle.kind === "builtin";
          return <li key={principle.id}>
            <strong>{principle.title}</strong>{" "}
            <Badge tone={builtin ? "muted" : "info"}>{builtin ? "Built-in · read-only" : "Custom"}</Badge>{" "}
            <Badge>{humanise(principle.category)}</Badge>{" "}
            <span className="quiet">{principle.rules.length} {principle.rules.length === 1 ? "rule" : "rules"}</span>
            {principle.summary && <p>{principle.summary}</p>}
            {principle.rules.length > 0 && <details><summary>Rules ({principle.rules.length})</summary><ul>
              {principle.rules.map(rule => <li key={rule.id}><Badge>{humanise(rule.kind)}</Badge> {rule.text}{" "}
                <span className="quiet">weight {rule.weight}</span></li>)}
            </ul></details>}
            {principle.sources.length > 0 && <p className="helper">Sources: {principle.sources.map(source => source.title).join(", ")}</p>}
            <span className="button-line">
              {activeItem
                ? <Button aria-label={`Deactivate ${principle.title}`} disabled={busyId === principle.id || savingActive}
                    onClick={() => props.onRemove?.(principle.id)}>Deactivate</Button>
                : <Button aria-label={`Activate ${principle.title}`} disabled={busyId === principle.id || savingActive}
                    onClick={() => props.onActivate?.(principle.id)}>Activate</Button>}
              {!builtin && <Button aria-label={`Edit ${principle.title}`} disabled={busyId === principle.id}
                onClick={() => props.onEdit?.(principle)}>Edit</Button>}
              <Button aria-label={`Duplicate ${principle.title}`} disabled={busyId === principle.id}
                onClick={() => props.onDuplicate?.(principle.id)}>Duplicate</Button>
              {!builtin && <ConfirmButton confirmLabel="Delete principle" busy={busyId === principle.id}
                aria-label={`Delete ${principle.title}`} onConfirm={() => props.onDelete?.(principle.id)}>Delete</ConfirmButton>}
            </span>
          </li>;
        })}</ul>}
    </Card>

    {editor && form && <Card title={editor.mode === "edit" ? "Edit custom principle"
      : editor.draftTitle ? `Draft from ${editor.draftTitle}` : "New custom principle"}
      description={editor.mode === "edit" ? "Only custom principles can be edited."
        : "Saved as your own custom principle when you save."}>
      {editorNotice && <StatusMessage tone="warn">{editorNotice}</StatusMessage>}
      {editorStatus && <StatusMessage tone="ok">{editorStatus}</StatusMessage>}
      {errors.general && <StatusMessage tone="error">{errors.general}</StatusMessage>}
      <TextField label="Title" value={form.title} maxLength={80} disabled={savingEditor} error={errors.title}
        onChange={title => updateForm({ title })} />
      <Field label="Summary" error={errors.summary}><textarea rows={3} maxLength={400} value={form.summary}
        disabled={savingEditor} onChange={event => updateForm({ summary: event.target.value })} /></Field>
      <SelectField label="Category" value={form.category} options={CATEGORY_OPTIONS} disabled={savingEditor}
        error={errors.category} onChange={category => updateForm({ category: category as PrincipleCategory })} />
      <Field label="Rules" error={errors.rules} hint={`${form.rules.length} of ${PRINCIPLE_MAX_RULES} rules; weight 1–3.`}>
        {form.rules.map((rule, index) => <div className="button-line" key={`${rule.id}-${index}`}>
          <input aria-label={`Rule ${index + 1} text`} value={rule.text} maxLength={300} disabled={savingEditor}
            onChange={event => updateRule(index, { text: event.target.value })} />
          <select aria-label={`Rule ${index + 1} kind`} value={rule.kind} disabled={savingEditor}
            onChange={event => updateRule(index, { kind: event.target.value as RuleKind })}>
            {RULE_KINDS.map(kind => <option key={kind} value={kind}>{humanise(kind)}</option>)}
          </select>
          <input aria-label={`Rule ${index + 1} weight`} type="number" min={1} max={3} step={1} value={rule.weight}
            disabled={savingEditor} onChange={event => updateRule(index, { weight: Number(event.target.value) })} />
          <Button aria-label={`Remove rule ${index + 1}`} disabled={savingEditor}
            onClick={() => updateForm({ rules: form.rules.filter((_, i) => i !== index) })}>Remove</Button>
        </div>)}
        <Button disabled={savingEditor || form.rules.length >= PRINCIPLE_MAX_RULES}
          onClick={() => updateForm({ rules: [...form.rules, { id: nextRuleId(form.rules), text: "", kind: "do", weight: 1 }] })}>
          Add rule</Button>
      </Field>
      <Field label="Targets" error={errors.targets} hint="Numeric targets such as protein_g_per_kg = 1.6.">
        {form.targets.map((row, index) => <div className="button-line" key={index}>
          <input aria-label={`Target ${index + 1} key`} value={row.key} placeholder="key" disabled={savingEditor}
            onChange={event => updateTarget(index, { key: event.target.value })} />
          <input aria-label={`Target ${index + 1} value`} type="number" step="any" value={row.value ?? ""}
            disabled={savingEditor} onChange={event => updateTarget(index, { value: event.target.value === "" ? null : Number(event.target.value) })} />
          <Button aria-label={`Remove target ${index + 1}`} disabled={savingEditor}
            onClick={() => updateForm({ targets: form.targets.filter((_, i) => i !== index) })}>Remove</Button>
        </div>)}
        <Button disabled={savingEditor} onClick={() => updateForm({ targets: [...form.targets, { key: "", value: null }] })}>Add target</Button>
      </Field>
      <Field label="Sources" error={errors.sources}>
        {form.sources.map((source, index) => <div className="button-line" key={index}>
          <input aria-label={`Source ${index + 1} title`} value={source.title} maxLength={200} disabled={savingEditor}
            onChange={event => updateSource(index, { title: event.target.value })} />
          <input aria-label={`Source ${index + 1} URL`} value={source.url} maxLength={500} placeholder="https://…"
            disabled={savingEditor} onChange={event => updateSource(index, { url: event.target.value })} />
          <Button aria-label={`Remove source ${index + 1}`} disabled={savingEditor}
            onClick={() => updateForm({ sources: form.sources.filter((_, i) => i !== index) })}>Remove</Button>
        </div>)}
        <Button disabled={savingEditor} onClick={() => updateForm({ sources: [...form.sources, { title: "", url: "", document_id: null }] })}>Add source</Button>
      </Field>
      <div className="button-line">
        <Button variant="primary" busy={savingEditor} onClick={() => props.onSaveEditor?.()}>Save principle</Button>
        <Button disabled={savingEditor} onClick={() => props.onCancelEditor?.()}>Discard</Button>
      </div>
    </Card>}

    <Card title="Draft from document" description="Pick a document and Hale returns a validated draft; nothing is saved until you save it.">
      {draftProblem && <StatusMessage tone="error">{draftProblem}</StatusMessage>}
      {documents.length === 0
        ? <p className="helper">No documents yet. <Link to={myDataHref}>Upload one in My data</Link>.</p>
        : <div className="button-line">
          <SelectField label="Document" value={documentId} disabled={drafting}
            options={[{ value: "", label: "Select a document…" }, ...documents.map(doc => ({
              value: String(doc.id), label: `${doc.title} (${doc.status})`,
            }))]} onChange={value => props.onDocument?.(value)} />
          <Button busy={drafting} disabled={!documentId} onClick={() => props.onDraft?.()}>Draft from document</Button>
        </div>}
    </Card>
  </>;
}

export function HealthPrinciplesTab({ request, errors, person }: PageProps & { person?: string }) {
  const [library, setLibrary] = useState<HealthPrinciple[]>([]);
  const [active, setActive] = useState<ActivePrincipleDraft[]>([]);
  const [baseline, setBaseline] = useState<ActivePrincipleDraft[]>([]);
  const [documents, setDocuments] = useState<HealthDocument[]>([]);
  const [documentsProblem, setDocumentsProblem] = useState("");
  const [loaded, setLoaded] = useState(false);
  const [loading, setLoading] = useState(true);
  const [problem, setProblem] = useState("");
  const [libraryProblem, setLibraryProblem] = useState("");
  const [notice, setNotice] = useState("");
  const [status, setStatus] = useState("");
  const [activeError, setActiveError] = useState("");
  const [savingActive, setSavingActive] = useState(false);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [documentId, setDocumentId] = useState("");
  const [drafting, setDrafting] = useState(false);
  const [draftProblem, setDraftProblem] = useState("");
  const [editor, setEditor] = useState<EditorState | null>(null);
  const [editorErrors, setEditorErrors] = useState<PrincipleFormErrors>({});
  const [editorNotice, setEditorNotice] = useState("");
  const [editorStatus, setEditorStatus] = useState("");
  const [savingEditor, setSavingEditor] = useState(false);

  const load = useCallback(async () => {
    setLoading(true); setProblem(""); setLibraryProblem(""); setNotice(""); setStatus(""); setActiveError("");
    const result = await loadPrinciplesTabData(request, person, errors);
    if (result.principles) {
      setLibrary(result.principles.library);
      const next = activeFromServer(result.principles.active);
      setActive(next); setBaseline(next); setLoaded(true);
    } else setProblem(result.problem);
    setDocuments(result.documents); setDocumentsProblem(result.documentsProblem);
    setDocumentId(current => current || (result.documents[0] ? String(result.documents[0].id) : ""));
    setLoading(false);
  }, [request, errors, person]);
  useEffect(() => { void load(); }, [load]);
  const dirty = activeDirty(baseline, active) || Boolean(editor && JSON.stringify(editor.form) !== JSON.stringify(editor.baseline));
  useLeaveGuard(dirty && !savingActive && !savingEditor, "You have unsaved principle changes. Leave this page?");

  const clearMessages = () => { setStatus(""); setNotice(""); setLibraryProblem(""); setActiveError(""); };
  const changeActive = (next: (current: ActivePrincipleDraft[]) => ActivePrincipleDraft[]) => {
    setActive(current => next(current)); setActiveError(""); setStatus(""); setNotice("");
  };
  function activate(id: string) {
    if (active.some(item => item.principle_id === id)) return;
    if (active.length >= PRINCIPLE_MAX_ACTIVE) { setActiveError(`At most ${PRINCIPLE_MAX_ACTIVE} active principles. Deactivate one first.`); return; }
    changeActive(current => [...current, { principle_id: id, strictness: "firm", note: "" }]);
  }
  async function saveActive() {
    if (savingActive) return;
    setSavingActive(true); clearMessages();
    try {
      const saved = await saveActivePrinciples(request, person, active), next = activeFromServer(saved);
      setActive(next); setBaseline(next); setStatus("Active principles saved.");
    } catch (error) {
      if (error instanceof APIError && error.status === 401) errors(error);
      setActiveError(principleProblemText(error));
    } finally { setSavingActive(false); }
  }
  function openEdit(principle: HealthPrinciple) {
    const form = principleFormFrom(principle);
    setEditor({ mode: "edit", id: principle.id, rev: principle.rev, baseline: principleFormFrom(principle), form });
    setEditorErrors({}); setEditorNotice(""); setEditorStatus(""); setNotice(""); setStatus("");
  }
  function openAdd() {
    setEditor({ mode: "create", baseline: emptyPrincipleForm(), form: emptyPrincipleForm() });
    setEditorErrors({}); setEditorNotice(""); setEditorStatus(""); setNotice(""); setStatus("");
  }
  async function libraryAction(id: string, action: () => Promise<HealthPrinciple | void>, outcome: (row?: HealthPrinciple) => string): Promise<boolean> {
    if (busyId) return false;
    setBusyId(id); clearMessages();
    try {
      const row = await action();
      if (row) setLibrary(current => current.some(item => item.id === row.id)
        ? current.map(item => item.id === row.id ? row : item) : [...current, row]);
      setStatus(outcome(row ?? undefined));
      return true;
    } catch (error) {
      if (error instanceof APIError && error.status === 401) errors(error);
      setLibraryProblem(principleProblemText(error));
      return false;
    } finally { setBusyId(null); }
  }
  const duplicate = (id: string) => void libraryAction(id, () => duplicatePrinciple(request, person, id),
    row => `Duplicated as “${row?.title ?? "new custom principle"}”.`);
  function removePrinciple(id: string) {
    const title = library.find(item => item.id === id)?.title ?? id;
    void libraryAction(id, async () => { await deletePrinciple(request, person, id); }, () => `Deleted “${title}”.`)
      .then(ok => {
        if (!ok) return;
        setActive(current => current.filter(item => item.principle_id !== id));
        setBaseline(current => current.filter(item => item.principle_id !== id));
        if (editor?.id === id) setEditor(null);
      });
  }
  async function draftFromDocument() {
    const id = Number(documentId);
    if (!id || drafting) return;
    setDrafting(true); setDraftProblem(""); setNotice(""); setStatus(""); setLibraryProblem("");
    try {
      const draft = await draftPrincipleFromDocument(request, person, id);
      const document = documents.find(item => item.id === id);
      setEditor({ mode: "create", baseline: emptyPrincipleForm(), form: principleFormFrom(draft), draftTitle: document?.title });
      setEditorErrors({}); setEditorNotice(""); setEditorStatus("");
      setNotice(`Draft from ${document?.title ?? "document"} is not saved yet. Review and save to create a custom principle, or discard.`);
    } catch (error) {
      if (error instanceof APIError && error.status === 401) errors(error);
      setDraftProblem(principleProblemText(error));
    } finally { setDrafting(false); }
  }
  async function saveEditor() {
    if (!editor || savingEditor) return;
    const editing: PrincipleEditing = editor.mode === "edit" && editor.id && editor.rev !== undefined
      ? { mode: "edit", id: editor.id, rev: editor.rev, baseline: editor.baseline }
      : { mode: "create", baseline: editor.baseline };
    setSavingEditor(true); setEditorErrors({}); setEditorNotice(""); setEditorStatus(""); setStatus(""); setNotice("");
    const result = await savePrincipleDraft({ request, person, editing, form: editor.form });
    if (result.ok) {
      const saved = result.principle;
      setLibrary(current => current.some(item => item.id === saved.id) ? current.map(item => item.id === saved.id ? saved : item) : [...current, saved]);
      setEditor(null); setStatus(result.status);
    } else {
      if (result.error instanceof APIError && result.error.status === 401) errors(result.error);
      setEditorErrors(result.errors);
      if (result.conflict) {
        setEditorNotice("Changed elsewhere. The latest version was loaded and your edits were kept; review and save again.");
        if (result.draft && result.baseline) setEditor(current => current
          ? { ...current, rev: result.rev ?? current.rev, baseline: result.baseline!, form: result.draft! } : current);
      } else if (!Object.keys(result.errors).length) setEditorErrors({ general: result.message });
    }
    setSavingEditor(false);
  }
  return <PrinciplesView library={library} active={active} baseline={baseline} documents={documents}
    myDataHref={healthPath(person, "/health/data")} loaded={loaded} loading={loading} problem={problem}
    libraryProblem={libraryProblem} notice={notice} status={status} activeError={activeError}
    savingActive={savingActive} busyId={busyId} documentId={documentId} drafting={drafting} draftProblem={draftProblem}
    editor={editor} editorErrors={editorErrors} editorNotice={editorNotice} editorStatus={editorStatus}
    savingEditor={savingEditor} onRefresh={() => void load()} onSaveActive={() => void saveActive()}
    onDiscardActive={() => { setActive(baseline); setActiveError(""); setStatus(""); }}
    onMove={(index, delta) => changeActive(current => moveActive(current, index, delta))}
    onRemove={id => changeActive(current => current.filter(item => item.principle_id !== id))}
    onStrictness={(index, value) => changeActive(current => current.map((item, i) => i === index ? { ...item, strictness: value } : item))}
    onNote={(index, value) => changeActive(current => current.map((item, i) => i === index ? { ...item, note: value } : item))}
    onActivate={activate} onEdit={openEdit} onDuplicate={duplicate} onDelete={removePrinciple} onAdd={openAdd}
    onDocument={value => { setDocumentId(value); setDraftProblem(""); }}
    onDraft={() => void draftFromDocument()}
    onForm={form => { setEditor(current => current ? { ...current, form } : current); setEditorErrors({}); setEditorStatus(""); setEditorNotice(""); }}
    onSaveEditor={() => void saveEditor()}
    onCancelEditor={() => { if (!savingEditor) { setEditor(null); setEditorErrors({}); setEditorNotice(""); setEditorStatus(""); } }} />;
}
