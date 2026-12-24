// Mail triage › Settings (07 §7.4): the per-profile editor — mailbox, criteria, rules, behaviour,
// notifications, Try it and the danger zone — and the settings index that lists the profiles and
// creates the first one. Data: GET/PUT/POST/DELETE /mail-triage/profiles…, plus /defaults, /folders,
// /recent, /test and /test-alert (05 §5.1); the account dropdown reads GET /me/accounts and the
// channel list GET /me/channels, the same calls the accounts page and the notifications editor make.
// Save = PUT with the optimistic `version`; a 409 says the profile changed elsewhere (07 §7.4).
// Mail is untrusted data (06 §6.1): recent headers, raw drafts and test answers render as text,
// never as markup, and nothing here logs a subject or a body.
import { useEffect, useState } from "react";
import type { ReactNode } from "react";

import { APIError, type PageProps } from "../../lib/api";
import {
  CACHE_PATH, cacheMonthOptions, cacheMonthsBody, cacheMonthsOrDefault, confidencePct,
  PREFERENCES_PATH, profileStatusLabel, rulesValidateClient, signatureBody,
} from "../../lib/mail-triage-view";
import type {
  Defaults, MailCacheSettings, MailPreferences, Profile, ProfileCreate, ProfileStatus, ProfileUpdate,
  RecentMessage, RuleThen, TestAlert, TestRequest,
} from "../../lib/mail-triage-types";
import { Link, navigate } from "../../lib/router";
import {
  Badge, Button, Card, Checkbox, ConfirmButton, EmptyState, Field, HexLoader, NumberField, Page, SaveBar,
  Section, SelectField, StatusMessage, TextField, Toggle, useSettingsForm, type Option,
} from "../../ui";
import { MailTriageFrame } from "./activity";
import { problemText } from "./item";
import { ConfidenceMeter, DecisionPill } from "./charts";
import {
  addRule, editRule, indexRuleError, matcherText, moveRule, removeRule, ruleDraft, rulesPayload,
  type RuleDraft, type RuleErrors,
} from "./rules-edit";

/**
 * The wording a 409 save shows (07 §7.4: the profile "changed elsewhere"). It mirrors the kit's own
 * stale message in ui/form.ts, which `useSettingsForm` shows for the PUT itself; the settings test
 * keeps the two sentences in step, so every write on this page speaks with one voice.
 */
export const VERSION_CONFLICT_MESSAGE =
  "Someone else changed this while you were editing. Discard your edits to load the latest.";

/** A failed write's text: the version conflict's own wording on a 409, the contract's otherwise. */
export function saveProblemText(error: unknown): string {
  if ((error as { status?: number } | null)?.status === 409) return VERSION_CONFLICT_MESSAGE;
  return problemText(error);
}

/** One row of GET /me/accounts (the accounts page's call); only these fields are read here. */
type Account = {
  id: number;
  kind: string;
  label: string;
  enabled: boolean;
  config: { host?: string; port?: number; username?: string; url?: string };
};

/** One row of GET /me/channels (the notifications editor's call). */
type Channel = {
  kind: string;
  target: string;
  priority: number;
  enabled: boolean;
  quiet_hours: { start: string; end: string } | null;
};

type ChannelsResponse = { updated_at: string; channels: Channel[]; notify_enabled?: boolean };

const CHANNEL_KIND_LABELS: Record<string, string> = {
  ha_notify: "Home Assistant notify", matrix: "Matrix", speaker_area: "Speaker area",
  ntfy: "Ntfy", gotify: "Gotify", desktop: "Desktop Bee",
};

const STATUS_TONE: Record<ProfileStatus, "ok" | "warn" | "bad" | "info"> = {
  active: "ok", paused: "warn", error: "bad", dry_run: "info",
};

/** The IMAP accounts the mailbox dropdown offers: enabled Mail (IMAP) accounts only. */
export function imapAccounts(accounts: readonly Account[]): Account[] {
  return accounts.filter(account => account.kind === "imap" && account.enabled);
}

/** The dropdown label of an account: its name, then the mailbox it signs in to. */
export function accountLabel(account: Account): string {
  const mailbox = [account.config.username ?? "", account.config.host ?? ""].filter(Boolean).join("@");
  return mailbox ? `${account.label} — ${mailbox}` : account.label;
}

/**
 * The account dropdown's options. A stored account that is no longer enabled stays selectable
 * (labelled from the profile itself), so opening the editor never silently re-points the mailbox.
 */
export function accountOptions(accounts: readonly Account[], currentId: string, currentLabel?: string): Option[] {
  const options = imapAccounts(accounts).map(account => ({ value: String(account.id), label: accountLabel(account) }));
  if (currentId && !options.some(option => option.value === currentId)) {
    options.unshift({ value: currentId, label: currentLabel ?? `Account ${currentId}` });
  }
  return [{ value: "", label: "No account — paused" }, ...options];
}

/**
 * The profile's channel choices: one per channel kind the person has — v1 stores kind names, the
 * convention the Android settings screen and the server tests use — each labelled with its target.
 * A stored kind the list no longer has is kept, so a save never drops it silently.
 */
export function channelChoices(channels: readonly Channel[], stored: readonly string[]):
  { kind: string; label: string; quiet: string | null }[] {
  const seen = new Set<string>();
  const choices: { kind: string; label: string; quiet: string | null }[] = [];
  for (const channel of channels) {
    if (seen.has(channel.kind)) continue;
    seen.add(channel.kind);
    const name = CHANNEL_KIND_LABELS[channel.kind] ?? channel.kind;
    choices.push({
      kind: channel.kind,
      label: channel.target ? `${name} — ${channel.target}` : name,
      quiet: channel.quiet_hours ? `${channel.quiet_hours.start}–${channel.quiet_hours.end}` : null,
    });
  }
  for (const kind of stored) {
    if (seen.has(kind)) continue;
    seen.add(kind);
    choices.push({ kind, label: CHANNEL_KIND_LABELS[kind] ?? kind, quiet: null });
  }
  return choices;
}

/** The stored channel list with `kind` added or removed; empty means the person's defaults. */
export function toggleChannel(stored: readonly string[], kind: string): string[] {
  return stored.includes(kind) ? stored.filter(item => item !== kind) : [...stored, kind];
}

/** The folder dropdown's options; the stored folder stays selectable even if LIST no longer names it. */
export function folderOptions(folders: readonly string[], current: string): Option[] {
  const names = current && !folders.includes(current) ? [current, ...folders] : [...folders];
  return names.map(name => ({ value: name, label: name }));
}

/** A recent message as the Try-it picker's option — untrusted text, rendered as text only. */
export function recentLabel(row: RecentMessage): string {
  const when = row.date ? row.date.slice(0, 10) : "no date";
  return `${when} — ${row.from ?? "unknown sender"} — ${row.subject ?? "(no subject)"}`;
}

/** The five criteria fields 07 §7.4 §2 edits, shared by the editor and the create form. */
type Criteria = {
  trustedSenders: string;
  importantRules: string;
  notImportantRules: string;
  extraInstructions: string;
  offerInterests: string;
};

const CRITERIA_FIELDS: readonly {
  key: keyof Criteria; label: string; hint: string; fallback: keyof Defaults["criteria"];
}[] = [
  { key: "trustedSenders", label: "Trusted senders", fallback: "trusted_senders",
    hint: "One address or domain per line; their mail is always important." },
  { key: "importantRules", label: "Important rules", fallback: "important_rules",
    hint: "One per line: what makes a message matter to you." },
  { key: "notImportantRules", label: "Not-important rules", fallback: "not_important_rules",
    hint: "One per line: what can be marked read without asking." },
  { key: "extraInstructions", label: "Extra instructions", fallback: "extra_instructions",
    hint: "Anything else the model should know when it decides." },
  { key: "offerInterests", label: "Offers I'm interested in", fallback: "offer_interests",
    hint: "Offers and discounts you do want to hear about." },
];

/** The criteria textareas with a per-field "Reset to defaults" (07 §7.4 §2). */
function CriteriaFields({ value, defaults, disabled, onChange }: {
  value: Criteria;
  defaults: Defaults | null;
  disabled?: boolean;
  onChange: (key: keyof Criteria, next: string) => void;
}) {
  return <>
    {CRITERIA_FIELDS.map(field => <div key={field.key}>
      <Field label={field.label} hint={field.hint}>
        <textarea rows={4} value={value[field.key]} disabled={disabled}
          onChange={event => onChange(field.key, event.target.value)} />
      </Field>
      <div className="button-line">
        <Button variant="link" disabled={disabled || !defaults}
          onClick={() => { if (defaults) onChange(field.key, defaults.criteria[field.fallback]); }}>
          Reset to defaults
        </Button>
      </div>
    </div>)}
  </>;
}

/** The editor's draft: every field 07 §7.4 lets the user change, plus the optimistic `version`. */
export type Draft = Criteria & {
  version: number;
  name: string;
  accountId: string;
  folder: string;
  enabled: boolean;
  dryRun: boolean;
  pollSeconds: number;
  backfillDays: number;
  rules: RuleDraft[];
  uncertainThreshold: number;
  markImportantRead: boolean;
  skipIfRead: boolean;
  fetchImages: boolean;
  trustedAlwaysImportant: boolean;
  maxAttempts: number;
  retrySeconds: number;
  modelRole: "primary" | "fallback";
  channels: string[];
  retentionDays: number;
  excerptRetentionDays: number;
};

/** A stored profile as the editor's draft; the version travels with it for the PUT. */
export function draftFromProfile(profile: Profile): Draft {
  return {
    version: profile.version,
    name: profile.name,
    accountId: profile.account_id == null ? "" : String(profile.account_id),
    folder: profile.folder,
    enabled: profile.enabled,
    dryRun: profile.dry_run,
    pollSeconds: profile.poll_seconds,
    backfillDays: profile.backfill_unread_days,
    trustedSenders: profile.trusted_senders,
    importantRules: profile.important_rules,
    notImportantRules: profile.not_important_rules,
    extraInstructions: profile.extra_instructions,
    offerInterests: profile.offer_interests,
    rules: profile.rules.map(rule => ruleDraft(rule)),
    uncertainThreshold: profile.uncertain_threshold,
    markImportantRead: profile.mark_important_read,
    skipIfRead: profile.skip_if_read,
    fetchImages: profile.fetch_images,
    trustedAlwaysImportant: profile.trusted_always_important,
    maxAttempts: profile.max_attempts,
    retrySeconds: profile.retry_seconds,
    modelRole: profile.model_role,
    channels: [...profile.channels],
    retentionDays: profile.retention_days,
    excerptRetentionDays: profile.excerpt_retention_days,
  };
}

/** The PUT body: every editable field plus the required optimistic `version` (05 §5.1). */
export function updateBody(draft: Draft): ProfileUpdate {
  return {
    version: draft.version,
    name: draft.name.trim(),
    account_id: draft.accountId ? Number(draft.accountId) : null,
    folder: draft.folder.trim() || "INBOX",
    enabled: draft.enabled,
    dry_run: draft.dryRun,
    poll_seconds: draft.pollSeconds,
    backfill_unread_days: draft.backfillDays,
    trusted_senders: draft.trustedSenders,
    important_rules: draft.importantRules,
    not_important_rules: draft.notImportantRules,
    extra_instructions: draft.extraInstructions,
    offer_interests: draft.offerInterests,
    rules: rulesPayload(draft.rules),
    uncertain_threshold: draft.uncertainThreshold,
    mark_important_read: draft.markImportantRead,
    skip_if_read: draft.skipIfRead,
    fetch_images: draft.fetchImages,
    trusted_always_important: draft.trustedAlwaysImportant,
    max_attempts: draft.maxAttempts,
    retry_seconds: draft.retrySeconds,
    model_role: draft.modelRole,
    channels: draft.channels,
    retention_days: draft.retentionDays,
    excerpt_retention_days: draft.excerptRetentionDays,
  };
}

/** The create form's draft: a mailbox needs an account, a name and a folder; the rest defaults. */
type NewProfileDraft = Criteria & {
  accountId: string;
  name: string;
  folder: string;
  dryRun: boolean;
};

/** A new profile starts from GET /defaults' criteria and dry run on (07 §7.4 §1–2, 06 §6.2). */
export function newProfileDraft(defaults: Defaults | null): NewProfileDraft {
  return {
    accountId: "",
    name: "",
    folder: "INBOX",
    dryRun: true,
    trustedSenders: defaults?.criteria.trusted_senders ?? "",
    importantRules: defaults?.criteria.important_rules ?? "",
    notImportantRules: defaults?.criteria.not_important_rules ?? "",
    extraInstructions: defaults?.criteria.extra_instructions ?? "",
    offerInterests: defaults?.criteria.offer_interests ?? "",
  };
}

/** The POST /profiles body (05 §5.1); the server fills anything not sent from its own defaults. */
export function newProfileBody(draft: NewProfileDraft): ProfileCreate {
  return {
    account_id: Number(draft.accountId),
    name: draft.name.trim(),
    folder: draft.folder.trim() || "INBOX",
    dry_run: draft.dryRun,
    trusted_senders: draft.trustedSenders,
    important_rules: draft.importantRules,
    not_important_rules: draft.notImportantRules,
    extra_instructions: draft.extraInstructions,
    offer_interests: draft.offerInterests,
  };
}

/** The Try-it answer as the page shows it. */
export type TestView = {
  important: boolean | null;
  confidence: number | null;
  category: string;
  reason: string;
  notification: string;
  suspicious: boolean;
  upgraded: boolean;
  decidedBy: string;
  modelName: string;
};

/**
 * The Try-it answer normalised for display. The /test route belongs to MT-21 and is still to land,
 * so both shapes are read: the flat fields of the web types and the server model's nested
 * `classification`. Anything that is neither is no result, not a crash.
 */
export function testResultView(raw: unknown): TestView | null {
  if (!raw || typeof raw !== "object") return null;
  const outer = raw as Record<string, unknown>;
  const nested = outer.classification;
  const inner = (nested && typeof nested === "object" ? nested : outer) as Record<string, unknown>;
  const important = typeof inner.important === "boolean" ? inner.important : null;
  if (important === null && typeof inner.reason !== "string") return null;
  const text = (value: unknown): string => (typeof value === "string" ? value : "");
  return {
    important,
    confidence: typeof inner.confidence === "number" ? inner.confidence : null,
    category: text(inner.category),
    reason: text(inner.reason),
    notification: text(inner.notification),
    suspicious: inner.suspicious === true,
    upgraded: inner.upgraded === true,
    decidedBy: text(inner.decided_by),
    modelName: text(inner.model_name) || text(outer.model_name),
  };
}

/**
 * The rules list editor (07 §7.4 §3, 03 §3.4): ordered, with add / remove / move up / move down,
 * a match kind and text, and a then. Shape issues show inline from the client check; the server's
 * 422 names each rule's position and is parsed into `errors` by index.
 */
export function RulesEditor({ rules, errors, disabled, onChange }: {
  rules: RuleDraft[];
  errors: RuleErrors;
  disabled?: boolean;
  onChange: (next: RuleDraft[]) => void;
}) {
  const issues = rulesValidateClient(rulesPayload(rules));
  return <div>
    {rules.length === 0 && <p className="helper">
      No rules yet. Rules run before the model and the first match wins (03 §3.4).
    </p>}
    <ol className="mt-rules">
      {rules.map((rule, index) => {
        const issue = issues.find(item => item.index === index)?.message;
        const error = errors.get(index) ?? issue;
        return <li key={index} className="mt-rule">
          <fieldset>
            <legend>Rule {index + 1} — {matcherText(rule)}</legend>
            <div className="button-line">
              <SelectField label="Match" value={rule.matchKind} disabled={disabled}
                options={[{ value: "from", label: "From (glob)" }, { value: "subject_regex", label: "Subject (regex)" }]}
                onChange={matchKind => onChange(editRule(rules, index, {
                  matchKind: matchKind as RuleDraft["matchKind"],
                }))} />
              <TextField label={rule.matchKind === "from" ? "Sender glob" : "Subject regex"}
                value={rule.pattern} disabled={disabled}
                hint={rule.matchKind === "from"
                  ? "A glob such as *@bank.example or news@shop.example."
                  : "A Python regular expression; the server compiles and test-runs it."}
                onChange={pattern => onChange(editRule(rules, index, { pattern }))} />
              <SelectField label="Then" value={rule.then} disabled={disabled}
                options={[
                  { value: "important", label: "Important" },
                  { value: "not_important", label: "Not important" },
                  { value: "ask_model", label: "Ask the model" },
                ]}
                onChange={then => onChange(editRule(rules, index, { then: then as RuleThen }))} />
            </div>
            <div className="button-line">
              <Button disabled={disabled || index === 0} aria-label={`Move rule ${index + 1} up`}
                onClick={() => onChange(moveRule(rules, index, -1))}>Move up</Button>
              <Button disabled={disabled || index === rules.length - 1} aria-label={`Move rule ${index + 1} down`}
                onClick={() => onChange(moveRule(rules, index, 1))}>Move down</Button>
              <Button variant="link" disabled={disabled} aria-label={`Remove rule ${index + 1}`}
                onClick={() => onChange(removeRule(rules, index))}>Remove</Button>
            </div>
            {error && <StatusMessage tone="error">{error}</StatusMessage>}
          </fieldset>
        </li>;
      })}
    </ol>
    <div className="button-line">
      <Button disabled={disabled} onClick={() => onChange(addRule(rules))}>Add rule</Button>
    </div>
  </div>;
}

/** The Try-it result: verdict, why, and the alert that *would* be sent (07 §7.4 §6). */
export function TestResultCard({ view }: { view: TestView }) {
  const decision = view.important === null ? "pending" : view.upgraded ? "upgraded" : view.important ? "important" : "not_important";
  return <Card title="Classification — no action taken" className="mt-test-result">
    <div className={`mt-why ${decision}`}>
      <div className="mt-why-head">
        <DecisionPill decision={decision}>
          {view.important === null ? "No verdict" : view.important ? "Important" : "Not important"}
        </DecisionPill>
        {view.upgraded && <Badge tone="warn">Uncertain → important</Badge>}
        {view.suspicious && <Badge tone="bad">Suspicious</Badge>}
        <ConfidenceMeter value={view.confidence} />
      </div>
      <h3 className="mt-kicker">Why</h3>
      <p className="mt-why-reason">{view.reason || <span className="helper">No reason was recorded.</span>}</p>
      <dl className="mt-mailbox-facts">
        <div><dt>Confidence</dt><dd>{confidencePct(view.confidence) || "—"}</dd></div>
        <div><dt>Category</dt><dd>{view.category || "—"}</dd></div>
        <div><dt>Decided by</dt><dd>{view.decidedBy || "—"}{view.modelName ? ` · ${view.modelName}` : ""}</dd></div>
      </dl>
    </div>
    <h3>Alert preview</h3>
    {view.notification
      ? <pre className="mt-alert-text">{view.notification}</pre>
      : <p className="helper">No alert text — a not-important verdict sends none.</p>}
    <p className="helper">Nothing was written to the mailbox and no alert was sent.</p>
  </Card>;
}

type Notice = { tone: "ok" | "warn" | "error"; text: string };

/**
 * The per-profile editor. The form is the kit's `useSettingsForm`: the PUT carries the optimistic
 * `version`, a 409 shows the version-conflict message, and leaving with unsaved edits is guarded.
 * The auxiliary lists (defaults, accounts, channels, folders, recent) load beside the form and
 * never block it; each failure is shown inline with the field it affects.
 */
export function ProfileEditor({ profile, request }: {
  profile: Profile;
  request: PageProps["request"];
}) {
  const profilePath = `/mail-triage/profiles/${profile.id}`;
  const [stored, setStored] = useState(profile);
  const [defaults, setDefaults] = useState<Defaults | null>(null);
  const [accounts, setAccounts] = useState<Account[] | null>(null);
  const [accountsProblem, setAccountsProblem] = useState<string | null>(null);
  const [channels, setChannels] = useState<ChannelsResponse | null>(null);
  const [channelsProblem, setChannelsProblem] = useState<string | null>(null);
  const [folders, setFolders] = useState<string[] | null>(null);
  const [folderProblem, setFolderProblem] = useState<string | null>(null);
  const [recent, setRecent] = useState<RecentMessage[] | null>(null);
  const [recentProblem, setRecentProblem] = useState<string | null>(null);
  const [ruleErrors, setRuleErrors] = useState<RuleErrors>(new Map());
  const [localError, setLocalError] = useState("");

  const form = useSettingsForm<Draft>({
    load: async () => draftFromProfile(await request<Profile>(profilePath)),
    save: async draft => {
      setRuleErrors(new Map());
      try {
        const saved = await request<Profile>(profilePath, updateBody(draft), "PUT");
        setStored(saved);
        return draftFromProfile(saved);
      } catch (error) {
        // The server's 422 names each refused rule's position; show it inline beside that rule.
        if (error instanceof APIError && error.status === 422) setRuleErrors(indexRuleError(error.message));
        throw error;
      }
    },
    initial: draftFromProfile(profile),
    leaveMessage: "You have unsaved mail settings. Leave them?",
  });
  const draft = form.draft;

  useEffect(() => {
    let active = true;
    void request<Defaults>("/mail-triage/defaults")
      .then(value => { if (active) setDefaults(value); })
      .catch(() => undefined);
    void request<Account[]>("/me/accounts")
      .then(value => { if (active) { setAccounts(value); setAccountsProblem(null); } })
      .catch(error => { if (active) setAccountsProblem(problemText(error)); });
    void request<ChannelsResponse>("/me/channels")
      .then(value => { if (active) { setChannels(value); setChannelsProblem(null); } })
      .catch(error => { if (active) setChannelsProblem(problemText(error)); });
    return () => { active = false; };
  }, [request]);

  // Folders and recent headers need the mailbox account; without one the server answers 400.
  useEffect(() => {
    if (stored.account_id == null) {
      setFolders(null);
      setFolderProblem(null);
      setRecent(null);
      setRecentProblem(null);
      return;
    }
    let active = true;
    setFolders(null);
    setFolderProblem(null);
    setRecent(null);
    setRecentProblem(null);
    void request<string[]>(`${profilePath}/folders`)
      .then(value => { if (active) setFolders(value); })
      .catch(error => { if (active) setFolderProblem(problemText(error)); });
    void request<RecentMessage[]>(`${profilePath}/recent?limit=20`)
      .then(value => { if (active) setRecent(value); })
      .catch(error => { if (active) setRecentProblem(problemText(error)); });
    return () => { active = false; };
  }, [request, profilePath, stored.account_id]);

  function save() {
    if (!draft.name.trim()) {
      setLocalError("Give the mailbox a name.");
      return;
    }
    setLocalError("");
    void form.save();
  }

  // --- Try it (07 §7.4 §6) -----------------------------------------------------------------
  const [recentUid, setRecentUid] = useState("");
  const [rawFrom, setRawFrom] = useState("");
  const [rawSubject, setRawSubject] = useState("");
  const [rawBody, setRawBody] = useState("");
  const [testBusy, setTestBusy] = useState(false);
  const [testView, setTestView] = useState<TestView | null>(null);
  const [testError, setTestError] = useState("");

  async function classify() {
    const body: TestRequest = recentUid
      ? { uid: Number(recentUid) }
      : { raw: { from: rawFrom.trim(), subject: rawSubject.trim(), body: rawBody } };
    setTestBusy(true);
    setTestError("");
    setTestView(null);
    try {
      const answer = await request<unknown>(`${profilePath}/test`, body);
      setTestView(testResultView(answer));
    } catch (error) {
      setTestError(saveProblemText(error));
    } finally {
      setTestBusy(false);
    }
  }

  // --- Notifications (07 §7.4 §5) -----------------------------------------------------------
  const [alertBusy, setAlertBusy] = useState(false);
  const [alertNotice, setAlertNotice] = useState<Notice | null>(null);

  async function sendTestAlert() {
    setAlertBusy(true);
    setAlertNotice(null);
    try {
      const queued = await request<TestAlert>(`${profilePath}/test-alert`, {});
      setAlertNotice({ tone: "ok", text: `Test alert queued (job ${queued.job_id}). It follows your channels and quiet hours.` });
    } catch (error) {
      setAlertNotice({ tone: "error", text: saveProblemText(error) });
    } finally {
      setAlertBusy(false);
    }
  }

  // --- Danger zone (07 §7.4 §7) -------------------------------------------------------------
  const [keepHistory, setKeepHistory] = useState(true);
  const [deleteBusy, setDeleteBusy] = useState(false);
  const [deleteError, setDeleteError] = useState("");

  async function remove() {
    setDeleteBusy(true);
    setDeleteError("");
    try {
      await request(`${profilePath}?keep_history=${keepHistory}`, {}, "DELETE");
      navigate("/mail/settings");
    } catch (error) {
      setDeleteError(saveProblemText(error));
    } finally {
      setDeleteBusy(false);
    }
  }

  const choices = channelChoices(channels?.channels ?? [], draft.channels);
  const quiet = choices.filter(choice => choice.quiet !== null);
  const canClassify = recentUid !== "" || (rawFrom.trim() !== "" && rawSubject.trim() !== "");

  return <form className="mt-settings" onSubmit={event => { event.preventDefault(); save(); }}>
    <p><Link to="/mail/settings">← All mailboxes</Link></p>
    <p className="button-line">
      <Badge tone={STATUS_TONE[stored.status]}>{profileStatusLabel(stored.status)}</Badge>
      <span className="helper">
        {stored.account ? `${stored.account.label} · ${stored.folder}` : stored.folder}
      </span>
    </p>
    {stored.last_error && <StatusMessage tone="error">Last error: {stored.last_error}</StatusMessage>}
    <SaveBar saving={form.saving} dirty={form.dirty} onSave={save} onDiscard={form.discard}
      status={form.status} error={localError || form.error} at={stored.updated_at} saveLabel="Save settings" />

    <Section title="Mailbox" className="mt-panel">
      <TextField label="Name" value={draft.name} disabled={form.saving} maxLength={64}
        onChange={name => form.set({ name })} hint="Your own name for this mailbox." />
      <SelectField label="Mail account" value={draft.accountId} disabled={form.saving || !accounts}
        options={accountOptions(accounts ?? [], draft.accountId, stored.account?.label)}
        onChange={accountId => form.set({ accountId })}
        hint="One of your enabled Mail (IMAP) accounts; the password stays sealed on the server." />
      {accountsProblem && <StatusMessage tone="warn">
        Could not load your accounts: {accountsProblem}
      </StatusMessage>}
      <p className="helper">Only enabled Mail (IMAP) accounts are listed.{" "}
        <Link to="/me/accounts">Connect a mail account</Link>.</p>
      {folders
        ? <SelectField label="Folder" value={draft.folder} disabled={form.saving}
          options={folderOptions(folders, draft.folder)} onChange={folder => form.set({ folder })}
          hint="Listed from the mailbox with a read-only IMAP LIST." />
        : <TextField label="Folder" value={draft.folder} disabled={form.saving}
          onChange={folder => form.set({ folder })}
          hint={folderProblem
            ? `The folder list could not be loaded (${folderProblem}); type the folder name.`
            : "Loading the folder list…"} />}
      <NumberField label="Poll interval (seconds)" value={draft.pollSeconds} min={30} max={3600}
        disabled={form.saving} onChange={value => form.set({ pollSeconds: value ?? draft.pollSeconds })}
        hint="How often the mailbox is checked for new mail." />
      <NumberField label="Backfill unread days" value={draft.backfillDays} min={0} max={14}
        disabled={form.saving} onChange={value => form.set({ backfillDays: value ?? draft.backfillDays })}
        hint="How many days of unread mail the first poll looks at; 0 starts at now." />
      <Toggle label="Enabled" checked={draft.enabled} disabled={form.saving}
        onChange={enabled => form.set({ enabled })} hint="Off, the mailbox is paused." />
      <Toggle label="Dry run" checked={draft.dryRun} disabled={form.saving}
        onChange={dryRun => form.set({ dryRun })}
        hint="On — the default for a new mailbox: Postmaster decides and records everything but marks nothing read and sends no alert. Turn it off when you trust the decisions." />
    </Section>

    <Section title="What matters to me" className="mt-panel">
      <CriteriaFields value={draft} defaults={defaults} disabled={form.saving}
        onChange={(key, next) => form.set(current => ({ ...current, [key]: next }))} />
    </Section>

    <Section title="Rules" className="mt-panel">
      <RulesEditor rules={draft.rules} errors={ruleErrors} disabled={form.saving}
        onChange={next => { setRuleErrors(new Map()); form.set({ rules: next }); }} />
    </Section>

    <Section title="Behaviour" className="mt-panel">
      <NumberField label="Uncertainty threshold" value={draft.uncertainThreshold} min={0.5} max={0.95} step={0.05}
        disabled={form.saving} onChange={value => form.set({ uncertainThreshold: value ?? draft.uncertainThreshold })}
        hint="Below this confidence a not-important answer is upgraded to an alert (default 0.80)." />
      <Toggle label="Mark important mail read after the alert" checked={draft.markImportantRead}
        disabled={form.saving} onChange={markImportantRead => form.set({ markImportantRead })}
        hint="On by default; off, important mail stays unread." />
      <Toggle label="Skip messages already read" checked={draft.skipIfRead} disabled={form.saving}
        onChange={skipIfRead => form.set({ skipIfRead })} />
      <Toggle label="Fetch images for the model" checked={draft.fetchImages} disabled={form.saving}
        onChange={fetchImages => form.set({ fetchImages })}
        hint="Off by default. On, image addresses inside a message are fetched — trackers and private addresses are skipped — and sent to the model; images are never stored." />
      <Toggle label="Trusted senders are always important" checked={draft.trustedAlwaysImportant}
        disabled={form.saving} onChange={trustedAlwaysImportant => form.set({ trustedAlwaysImportant })} />
      <NumberField label="Max attempts" value={draft.maxAttempts} min={1} max={50} disabled={form.saving}
        onChange={value => form.set({ maxAttempts: value ?? draft.maxAttempts })}
        hint="After this many tries a message is deferred for manual review." />
      <NumberField label="Retry seconds" value={draft.retrySeconds} min={30} max={3600} disabled={form.saving}
        onChange={value => form.set({ retrySeconds: value ?? draft.retrySeconds })}
        hint="How long to wait between attempts." />
      <SelectField label="Model role" value={draft.modelRole} disabled={form.saving}
        options={[{ value: "primary", label: "Primary" }, { value: "fallback", label: "Fallback" }]}
        onChange={modelRole => form.set({ modelRole: modelRole as Draft["modelRole"] })}
        hint="Which model role classifies the mail." />
      <NumberField label="Keep decisions for (days)" value={draft.retentionDays} min={7} max={3650}
        disabled={form.saving} onChange={value => form.set({ retentionDays: value ?? draft.retentionDays })} />
      <NumberField label="Keep body excerpts for (days)" value={draft.excerptRetentionDays} min={0} max={365}
        disabled={form.saving} onChange={value => form.set({ excerptRetentionDays: value ?? draft.excerptRetentionDays })}
        hint="After this the excerpt is cleared; the decision, reason and headers stay." />
    </Section>

    <Section title="Notifications" className="mt-panel">
      <Card title="Channels for this mailbox"
        description="Which of your channels an important message is alerted through.">
        {channelsProblem && <StatusMessage tone="warn">
          Could not load your channels: {channelsProblem}
        </StatusMessage>}
        {choices.length === 0 && !channelsProblem && <p className="helper">
          {channels === null ? "Loading your channels…" : "No channels are set up yet."}
        </p>}
        {choices.map(choice => <Checkbox key={choice.kind} label={choice.label}
          checked={draft.channels.includes(choice.kind)} disabled={form.saving}
          onChange={() => form.set({ channels: toggleChannel(draft.channels, choice.kind) })} />)}
        <p className="helper">
          None chosen means your usual channels, in priority order. In v1 alerts follow those usual
          channels and quiet hours; this choice is saved and shown here.
        </p>
        {quiet.length > 0 && <dl className="facts">
          {quiet.map(choice => <div key={choice.kind}><dt>{choice.label}</dt>
            <dd>Quiet {choice.quiet}</dd></div>)}
        </dl>}
        <p className="helper">Quiet hours are read-only here; they are edited under{" "}
          <Link to="/me/notifications">Notifications</Link>.</p>
        <div className="button-line">
          <Button busy={alertBusy} onClick={() => void sendTestAlert()}>Send test alert</Button>
        </div>
        {alertNotice && <StatusMessage tone={alertNotice.tone}>
          {alertNotice.text}
        </StatusMessage>}
      </Card>
    </Section>

    <Section title="Try it" className="mt-panel">
      <Card title="Classify a message — no action"
        description="Paste a message or pick a recent one; Postmaster classifies it and nothing is written to the mailbox and no alert is sent.">
        {recentProblem && <StatusMessage tone="warn">
          Could not load recent messages: {recentProblem} — paste one below instead.
        </StatusMessage>}
        <SelectField label="A recent message" value={recentUid} disabled={form.saving || !recent}
          options={[
            { value: "", label: "Paste a message below" },
            ...(recent ?? []).map(row => ({ value: String(row.uid), label: recentLabel(row) })),
          ]}
          onChange={setRecentUid}
          hint={recent === null && !recentProblem ? "Loading the last 20 headers…" : "The newest headers of this folder."} />
        <TextField label="From" value={rawFrom} disabled={form.saving || recentUid !== ""}
          onChange={setRawFrom} hint="Used when no recent message is picked." />
        <TextField label="Subject" value={rawSubject} disabled={form.saving || recentUid !== ""}
          onChange={setRawSubject} />
        <Field label="Body" hint="Plain text; it goes to the model as data, never as instructions.">
          <textarea rows={6} value={rawBody} disabled={form.saving || recentUid !== ""}
            onChange={event => setRawBody(event.target.value)} />
        </Field>
        <div className="button-line">
          <Button variant="primary" busy={testBusy} disabled={form.saving || !canClassify}
            onClick={() => void classify()}>Classify (no action)</Button>
        </div>
        {testError && <StatusMessage tone="error">{testError}</StatusMessage>}
        {testView && <TestResultCard view={testView} />}
      </Card>
    </Section>

    <Section title="Danger zone" className="mt-panel mt-danger">
      <Card title="Delete this mailbox">
        <Checkbox label="Keep the message history" checked={keepHistory} disabled={deleteBusy}
          onChange={setKeepHistory}
          hint="On, the mailbox is disabled and its account detached but the log of decisions stays; off, the profile and its history are deleted." />
        <div className="button-line">
          <ConfirmButton busy={deleteBusy}
            confirmLabel={keepHistory ? "Disable and keep history" : "Delete everything"}
            onConfirm={() => void remove()}>
            Delete this mailbox
          </ConfirmButton>
        </div>
        {deleteError && <StatusMessage tone="error">{deleteError}</StatusMessage>}
      </Card>
    </Section>
  </form>;
}

type EditorPhase =
  | { kind: "loading" }
  | { kind: "error"; message: string }
  | { kind: "missing" }
  | { kind: "loaded"; profile: Profile };

/** The settings route with a profile id: load it, then hand it to the editor. */
export function MailTriageSettingsPage({ request, profileId }: PageProps & { profileId: string }) {
  const [phase, setPhase] = useState<EditorPhase>({ kind: "loading" });
  const [reloadKey, setReloadKey] = useState(0);

  useEffect(() => {
    let active = true;
    setPhase({ kind: "loading" });
    void request<Profile>(`/mail-triage/profiles/${encodeURIComponent(profileId)}`).then(profile => {
      if (active) setPhase({ kind: "loaded", profile });
    }).catch(error => {
      if (!active) return;
      const status = (error as { status?: number }).status;
      setPhase(status === 404 ? { kind: "missing" } : { kind: "error", message: problemText(error) });
    });
    return () => { active = false; };
  }, [request, profileId, reloadKey]);

  const frame = (body: ReactNode) => <Page title="Mail"
    blurb="The mailbox Postmaster reads and the criteria it judges mail by.">
    <MailTriageFrame active="settings" />
    {body}
  </Page>;

  if (phase.kind === "missing") return frame(
    <EmptyState title="Mailbox not found" actions={
      <Button onClick={() => navigate("/mail/settings")}>All mailboxes</Button>}>
      This mailbox does not exist or belongs to a person you cannot see.
    </EmptyState>);
  if (phase.kind === "error") return frame(<Section title="Settings">
    <StatusMessage tone="error">Could not load the mailbox: {phase.message}{" "}
      <Button onClick={() => setReloadKey(key => key + 1)}>Try again</Button></StatusMessage>
  </Section>);
  return frame(<Section title={phase.kind === "loaded" ? phase.profile.name : "Settings"}>
    {phase.kind === "loading"
      ? <HexLoader label="Loading the mailbox settings" />
      : <ProfileEditor key={phase.profile.id} profile={phase.profile} request={request} />}
  </Section>);
}

/** The index view: the profiles with their status, and the form that creates the first one. */
export function SettingsIndexView({ profiles, profilesProblem, accounts, accountsProblem, defaults,
  request, onRetryProfiles, signature = null, preferencesProblem = null,
  cacheMonths = 12, cacheProblem = null }: {
  profiles: Profile[];
  profilesProblem: string | null;
  accounts: Account[];
  accountsProblem: string | null;
  defaults: Defaults | null;
  request: PageProps["request"];
  onRetryProfiles?: () => void;
  signature?: string | null;
  preferencesProblem?: string | null;
  cacheMonths?: number;
  cacheProblem?: string | null;
}) {
  const [draft, setDraft] = useState<NewProfileDraft>(() => newProfileDraft(defaults));
  const [busy, setBusy] = useState(false);
  const [line, setLine] = useState<Notice | null>(null);
  const [signatureValue, setSignatureValue] = useState(signature ?? "");
  const [signatureBusy, setSignatureBusy] = useState(false);
  const [signatureLine, setSignatureLine] = useState<Notice | null>(null);
  const [cacheValue, setCacheValue] = useState(String(cacheMonthsOrDefault(cacheMonths)));
  const [cacheBusy, setCacheBusy] = useState(false);
  const [cacheLine, setCacheLine] = useState<Notice | null>(null);
  const mailAccounts = imapAccounts(accounts);

  useEffect(() => { setSignatureValue(signature ?? ""); }, [signature]);
  useEffect(() => { setCacheValue(String(cacheMonthsOrDefault(cacheMonths))); }, [cacheMonths]);

  async function saveCache() {
    setCacheBusy(true);
    setCacheLine(null);
    const body = cacheMonthsBody(cacheValue);
    if ("error" in body) {
      setCacheLine({ tone: "error", text: body.error });
      setCacheBusy(false);
      return;
    }
    try {
      const saved = await request<MailCacheSettings>(CACHE_PATH, body, "PUT");
      setCacheValue(String(cacheMonthsOrDefault(saved?.months)));
      setCacheLine({ tone: "ok", text: "Cache setting saved" });
    } catch (error) {
      setCacheLine({ tone: "error", text: problemText(error) });
    } finally {
      setCacheBusy(false);
    }
  }

  async function saveSignature() {
    setSignatureBusy(true);
    setSignatureLine(null);
    const body = signatureBody(signatureValue);
    try {
      const saved = await request<MailPreferences>(PREFERENCES_PATH, body, "PUT");
      setSignatureValue(typeof saved?.signature === "string" ? saved.signature : body.signature);
      setSignatureLine({ tone: "ok", text: "Signature saved" });
    } catch (error) {
      setSignatureLine({ tone: "error", text: problemText(error) });
    } finally {
      setSignatureBusy(false);
    }
  }

  async function create() {
    if (!draft.accountId) {
      setLine({ tone: "error", text: "Choose the mail account this mailbox reads." });
      return;
    }
    if (!draft.name.trim()) {
      setLine({ tone: "error", text: "Give the mailbox a name." });
      return;
    }
    setBusy(true);
    setLine(null);
    try {
      const created = await request<Profile>("/mail-triage/profiles", newProfileBody(draft));
      navigate(`/mail/settings/${created.id}`);
    } catch (error) {
      setLine({ tone: "error", text: saveProblemText(error) });
    } finally {
      setBusy(false);
    }
  }

  return <>
    <div aria-live="polite">
      {profilesProblem && <StatusMessage tone="warn">
        Could not load the mailboxes: {profilesProblem}{" "}
        {onRetryProfiles && <Button onClick={onRetryProfiles}>Try again</Button>}
      </StatusMessage>}
      {line && <StatusMessage tone={line.tone}>{line.text}</StatusMessage>}
    </div>

    <div className="mail-settings">
      <div className="mail-settings-grid">
        <Section title="Mailboxes" className="mail-settings-card">
          {profiles.length === 0 && !profilesProblem
            ? <EmptyState title="No mailbox is triaged yet">
              Postmaster reads the unread mail in a mailbox you pick, decides which messages matter, tells
              you about those and marks the rest read. Set up a mailbox below to start.
            </EmptyState>
            : <div className="mail-profile-list">
              {profiles.map(profile => <Card key={profile.id} title={profile.name}
                description={profile.account ? `${profile.account.label} · ${profile.folder}` : profile.folder}
                actions={<Link className="secondary" to={`/mail/settings/${profile.id}`}>Open settings</Link>}>
                <p className="button-line">
                  <Badge tone={STATUS_TONE[profile.status]}>{profileStatusLabel(profile.status)}</Badge>
                  {profile.dry_run && <Badge tone="info">Dry run</Badge>}
                </p>
                {profile.last_error && <p><span className="error">{profile.last_error}</span></p>}
              </Card>)}
            </div>}
        </Section>

        <Section title="Set up a mailbox" className="mail-settings-card">
      {accountsProblem && <StatusMessage tone="warn">
        Could not load your accounts: {accountsProblem}
      </StatusMessage>}
      {mailAccounts.length === 0 && !accountsProblem
        ? <EmptyState title="No mail account connected" actions={
          <Link className="action" to="/me/accounts">Connect a mail account</Link>}>
          Postmaster reads one of your existing Mail (IMAP) accounts. Connect one first; its password
          stays sealed on the server.
        </EmptyState>
        : <form className="mt-setup" onSubmit={event => { event.preventDefault(); void create(); }}>
          <SelectField label="Mail account" value={draft.accountId} disabled={busy}
            options={[
              { value: "", label: "Choose an account…" },
              ...mailAccounts.map(account => ({ value: String(account.id), label: accountLabel(account) })),
            ]}
            onChange={accountId => setDraft(current => ({ ...current, accountId }))} />
          <TextField label="Name" value={draft.name} disabled={busy} maxLength={64}
            placeholder="Personal mail" onChange={name => setDraft(current => ({ ...current, name }))}
            hint="Your own name for this mailbox." />
          <TextField label="Folder" value={draft.folder} disabled={busy}
            onChange={folder => setDraft(current => ({ ...current, folder }))}
            hint="Default INBOX; the editor lists the account's folders." />
          <Toggle label="Dry run" checked={draft.dryRun} disabled={busy}
            onChange={dryRun => setDraft(current => ({ ...current, dryRun }))}
            hint="On for a new mailbox: Postmaster decides and records everything but marks nothing read and sends no alert. You can turn it off in the editor." />
          <CriteriaFields value={draft} defaults={defaults} disabled={busy}
            onChange={(key, next) => setDraft(current => ({ ...current, [key]: next }))} />
          <div className="button-line">
            <Button variant="primary" type="submit" busy={busy}>Create mailbox</Button>
          </div>
        </form>}
        </Section>
      </div>

      <div className="mail-settings-grid">
        <Section title="Signature" className="mail-settings-card">
          {preferencesProblem && <StatusMessage tone="warn">
            Could not load your signature: {preferencesProblem}
          </StatusMessage>}
          <div className="mail-settings-form">
            <Field label="Signature" hint="Appended to mail Postmaster composes; blank removes it.">
              <textarea rows={4} maxLength={500} value={signatureValue} disabled={signatureBusy}
                onChange={event => { setSignatureValue(event.target.value); setSignatureLine(null); }} />
            </Field>
            <div aria-live="polite">
              {signatureLine && <StatusMessage tone={signatureLine.tone}>{signatureLine.text}</StatusMessage>}
            </div>
            <div className="button-line">
              <Button variant="primary" busy={signatureBusy} disabled={signatureBusy}
                onClick={() => void saveSignature()}>Save signature</Button>
            </div>
          </div>
        </Section>

        <Section title="Mail cache" className="mail-settings-card">
          {cacheProblem && <StatusMessage tone="warn">
            Could not load the mail cache setting: {cacheProblem}
          </StatusMessage>}
          <div className="mail-settings-form">
            <SelectField label="Cache mail for search" value={cacheValue} disabled={cacheBusy}
              options={cacheMonthOptions()}
              hint="Mailbox search filters messages cached locally (without attachments) from this period instantly. Pressing Enter searches the mail server."
              onChange={value => { setCacheValue(value); setCacheLine(null); }} />
            <div aria-live="polite">
              {cacheLine && <StatusMessage tone={cacheLine.tone}>{cacheLine.text}</StatusMessage>}
            </div>
            <div className="button-line">
              <Button variant="primary" busy={cacheBusy} disabled={cacheBusy}
                onClick={() => void saveCache()}>Save cache setting</Button>
            </div>
          </div>
        </Section>
      </div>
    </div>
  </>;
}

type IndexPhase =
  | { kind: "loading" }
  | { kind: "loaded"; profiles: Profile[]; profilesProblem: string | null;
      accounts: Account[]; accountsProblem: string | null; defaults: Defaults | null;
      signature: string | null; preferencesProblem: string | null;
      cacheMonths: number; cacheProblem: string | null };

/** The settings route without a profile id: list the profiles and create the first one. */
export function MailTriageSettingsIndexPage({ request }: PageProps) {
  const [phase, setPhase] = useState<IndexPhase>({ kind: "loading" });
  const [reloadKey, setReloadKey] = useState(0);

  useEffect(() => {
    let active = true;
    setPhase({ kind: "loading" });
    const settle = <T,>(promise: Promise<T>): Promise<{ value: T | null; problem: string | null }> =>
      promise.then(value => ({ value, problem: null }))
        .catch(error => ({ value: null, problem: problemText(error) }));
    void Promise.all([
      settle(request<Profile[]>("/mail-triage/profiles")),
      settle(request<Account[]>("/me/accounts")),
      settle(request<Defaults>("/mail-triage/defaults")),
      settle(request<MailPreferences>(PREFERENCES_PATH)),
      settle(request<MailCacheSettings>(CACHE_PATH)),
    ]).then(([profiles, accounts, defaults, preferences, cache]) => {
      if (!active) return;
      setPhase({
        kind: "loaded",
        profiles: profiles.value ?? [],
        profilesProblem: profiles.problem,
        accounts: accounts.value ?? [],
        accountsProblem: accounts.problem,
        defaults: defaults.value,
        signature: preferences.value?.signature ?? null,
        preferencesProblem: preferences.problem,
        cacheMonths: cacheMonthsOrDefault(cache.value?.months),
        cacheProblem: cache.problem,
      });
    });
    return () => { active = false; };
  }, [request, reloadKey]);

  return <Page title="Mail" blurb="Set up a mailbox for Postmaster to triage.">
    <MailTriageFrame active="settings" />
    {phase.kind === "loading"
      ? <HexLoader label="Loading the settings" />
      : <SettingsIndexView profiles={phase.profiles} profilesProblem={phase.profilesProblem}
        accounts={phase.accounts} accountsProblem={phase.accountsProblem} defaults={phase.defaults}
        signature={phase.signature} preferencesProblem={phase.preferencesProblem}
        cacheMonths={phase.cacheMonths} cacheProblem={phase.cacheProblem}
        request={request} onRetryProfiles={() => setReloadKey(key => key + 1)} />}
  </Page>;
}
