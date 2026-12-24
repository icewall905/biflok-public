// Pure helpers for the Mail triage ("Postmaster") pages: labels, URL filters, profile status,
// client-side rule checks and decision diffs. No imports, so `node --test` loads this file as
// code.

export type TriageDecision = "important" | "not_important" | "upgraded" | "deferred" | "skipped" | "pending";
export type TriageProfileStatus = "active" | "paused" | "dry_run" | "error";
export type TriageAction = "marked_read" | "notified" | "notified_failed" | "dry_run" | "none";
export type TriageThen = "important" | "not_important" | "ask_model";

export type TriageFilters = {
  profile?: number;
  person?: string;
  decision?: TriageDecision;
  category?: string;
  action?: TriageAction;
  state?: string;
  corrected?: boolean;
  q?: string;
  since?: string;
  until?: string;
  cursor?: string;
  limit?: number;
};

export type TriageRule = {
  match: { from?: string; subject_regex?: string };
  then?: TriageThen | string;
};

export type RuleIssue = { index: number; field: "from" | "subject_regex" | "then"; message: string };

/** Something with the classification fields a decision history entry carries. */
export type DecisionLike = {
  important?: boolean | null;
  category?: string | null;
  reason?: string | null;
  confidence?: number | null;
  notification?: string | null;
} | null | undefined;

export const DECISIONS: readonly TriageDecision[] = ["important", "not_important", "upgraded", "deferred", "skipped", "pending"];
export const ACTIONS: readonly TriageAction[] = ["marked_read", "notified", "notified_failed", "dry_run", "none"];
export const FILTER_KEYS: readonly (keyof TriageFilters)[] = [
  "profile", "person", "decision", "category", "action", "state", "corrected", "q", "since", "until", "cursor", "limit",
];

/** "Important", "Not important", "Uncertain → important", "Deferred", "Skipped", "Processing"; unknown values pass through. */
export function decisionLabel(decision: string | null | undefined): string {
  switch (decision) {
    case "important": return "Important";
    case "not_important": return "Not important";
    case "upgraded": return "Uncertain → important";
    case "deferred": return "Deferred";
    case "skipped": return "Skipped";
    case "pending": return "Processing";
    case null:
    case undefined:
    case "": return "";
    default: return decision;
  }
}

/** "Notified", "Alert failed", "Marked read", "Dry run", "Left unread"; unknown values pass through. */
export function actionLabel(action: string | null | undefined): string {
  switch (action) {
    case "notified": return "Notified";
    case "notified_failed": return "Alert failed";
    case "marked_read": return "Marked read";
    case "dry_run": return "Dry run";
    case "none": return "Left unread";
    case null:
    case undefined:
    case "": return "";
    default: return action;
  }
}

/** A 0–1 confidence as a whole percentage: 92%, 0%, 100%; "" when unknown or not a number in range. */
export function confidencePct(confidence: number | null | undefined): string {
  if (confidence == null || !Number.isFinite(confidence)) return "";
  const pct = Math.round(confidence * 100);
  return `${Math.min(100, Math.max(0, pct))}%`;
}

function toFilters(value: string | URLSearchParams): TriageFilters {
  const params = typeof value === "string" ? new URLSearchParams(value) : value;
  const filters: TriageFilters = {};
  for (const key of FILTER_KEYS) {
    const raw = params.get(key);
    if (raw === null || raw === "") continue;
    if (key === "profile") {
      const id = Number(raw);
      if (Number.isInteger(id) && id > 0) filters.profile = id;
    } else if (key === "limit") {
      const n = Number(raw);
      if (Number.isFinite(n) && n > 0) filters.limit = Math.min(100, Math.round(n));
    } else if (key === "corrected") {
      if (raw === "true") filters.corrected = true;
      else if (raw === "false") filters.corrected = false;
    } else if (key === "decision") {
      if ((DECISIONS as readonly string[]).includes(raw)) filters.decision = raw as TriageDecision;
    } else if (key === "action") {
      if ((ACTIONS as readonly string[]).includes(raw)) filters.action = raw as TriageAction;
    } else {
      (filters as Record<string, unknown>)[key] = raw;
    }
  }
  return filters;
}

export function queryToFilters(query: string | URLSearchParams | null | undefined): TriageFilters {
  if (!query) return {};
  return toFilters(query);
}

/** The `/items` query string, "?" included, or "" for no filters. Unknown or empty fields are dropped. */
export function filtersToQuery(filters: TriageFilters | null | undefined): string {
  if (!filters) return "";
  const params = new URLSearchParams();
  for (const key of FILTER_KEYS) {
    const value = filters[key];
    if (value === undefined || value === null || value === "") continue;
    params.set(key, String(value));
  }
  const query = params.toString();
  return query ? `?${query}` : "";
}

export type ProfileStatusInput = {
  last_error?: string | null;
  enabled?: boolean;
  dry_run?: boolean;
};

/** Error beats paused, paused beats dry run, then active (05: status is computed from these). */
export function profileStatus(profile: ProfileStatusInput): TriageProfileStatus {
  if (profile.last_error) return "error";
  if (profile.enabled === false) return "paused";
  if (profile.dry_run === true) return "dry_run";
  return "active";
}

export function profileStatusLabel(status: ProfileStatusInput | TriageProfileStatus | string): string {
  const value = typeof status === "string" && (status === "active" || status === "paused" || status === "dry_run" || status === "error")
    ? status
    : profileStatus(status as ProfileStatusInput);
  switch (value) {
    case "error": return "Error";
    case "paused": return "Paused";
    case "dry_run": return "Dry run";
    default: return "Active";
  }
}

/**
 * Shape checks only (03 §3.4): each rule needs exactly one match (a non-empty `from` glob or a
 * non-empty `subject_regex`) and a `then` of important / not_important / ask_model. The regex is
 * Python `re` and is compiled and test-run by the server, which shows that error inline; this
 * never compiles it with JavaScript's `RegExp`, which rejects valid Python patterns such as
 * `(?P<name>…)` or `(?i:…)`.
 */
export function rulesValidateClient(rules: unknown): RuleIssue[] {
  if (rules === null || rules === undefined) return [];
  if (!Array.isArray(rules)) return [{ index: 0, field: "then", message: "Rules must be a list." }];
  const issues: RuleIssue[] = [];
  rules.forEach((rule, index) => {
    if (!rule || typeof rule !== "object" || Array.isArray(rule)) {
      issues.push({ index, field: "then", message: "A rule must be an object." });
      return;
    }
    const match = (rule as TriageRule).match;
    const then = (rule as TriageRule).then;
    const hasFrom = Boolean(match && typeof match === "object" && typeof match.from === "string" && match.from.trim());
    const regex = match && typeof match === "object" ? match.subject_regex : undefined;
    const hasRegex = typeof regex === "string" && regex.trim() !== "";
    if (hasFrom && hasRegex) {
      issues.push({ index, field: "from", message: "Use either a sender glob or a subject regex, not both." });
    } else if (!hasFrom && !hasRegex) {
      issues.push({ index, field: "from", message: "Enter a sender glob or a subject regex." });
    }
    if (then !== "important" && then !== "not_important" && then !== "ask_model") {
      issues.push({ index, field: "then", message: "Choose Important, Not important or Ask the model." });
    }
  });
  return issues;
}

export type DecisionDiffField = {
  field: "important" | "category" | "reason" | "confidence" | "notification";
  changed: boolean;
  from: string;
  to: string;
};

const yesNo = (value: boolean | null | undefined) => value == null ? "" : value ? "Important" : "Not important";

/** Field-by-field comparison of two classifications (re-run vs applied): only changed fields. */
export function diffDecisions(a: DecisionLike, b: DecisionLike): DecisionDiffField[] {
  const fields: Omit<DecisionDiffField, "changed">[] = [
    { field: "important", from: yesNo(a?.important), to: yesNo(b?.important) },
    { field: "category", from: a?.category ?? "", to: b?.category ?? "" },
    { field: "reason", from: a?.reason ?? "", to: b?.reason ?? "" },
    { field: "confidence", from: confidencePct(a?.confidence), to: confidencePct(b?.confidence) },
    { field: "notification", from: a?.notification ?? "", to: b?.notification ?? "" },
  ];
  return fields
    .map(field => ({ ...field, changed: field.from !== field.to }))
    .filter(field => field.changed);
}

// ---- Mail client (MC-17, 04 §4.2): the read routes' labels and query strings. ----

/** The special folder roles the mailbox labels; anything else shows the folder's own name. */
export type FolderRole = "inbox" | "sent" | "drafts" | "trash" | "junk" | "archive";

const FOLDER_LABELS: Record<FolderRole, string> = {
  inbox: "Inbox", sent: "Sent", drafts: "Drafts", trash: "Trash", junk: "Junk", archive: "Archive",
};

/** The label of a folder: its special role's name when it has one, its own display name otherwise. */
export function folderLabel(folder: { name: string; display?: string | null; special?: string | null }): string {
  const role = (folder.special ?? "").toLowerCase();
  if (role in FOLDER_LABELS) return FOLDER_LABELS[role as FolderRole];
  return folder.display || folder.name;
}

/** INBOX (or the folder the server calls inbox) first, then the server's order, case-insensitively. */
export function sortFolders<T extends { name: string; special?: string | null }>(folders: readonly T[]): T[] {
  const rank = (folder: T) => {
    const role = (folder.special ?? "").toLowerCase();
    if (role === "inbox" || folder.name.toLowerCase() === "inbox") return 0;
    return 1;
  };
  return [...folders].sort((a, b) => rank(a) - rank(b));
}

/** The search box's server limit: q longer than this (or non-ASCII) is a 422. */
export const SEARCH_MAX = 200;

/** How the message list is sourced: normal folder browsing, instant cached search, or live IMAP search. */
export type SearchMode = "browse" | "cached" | "server";

/**
 * Pick the list source: empty query browses the folder; the query the person submitted with
 * Enter searches the mail server; anything else filters cached mail instantly.
 */
export function searchMode(q: string, submittedQuery: string | null): SearchMode {
  if (!(q ?? "").trim()) return "browse";
  if (submittedQuery !== null && q === submittedQuery) return "server";
  return "cached";
}

/** The `/messages` query string, "?" included; absent filters are dropped (04 §4.2). */
export function messagesQuery(params: {
  folder?: string; offset?: number; limit?: number; q?: string; unread?: boolean;
}): string {
  const search: string[] = [];
  const add = (key: string, value: string | number | boolean | undefined) => {
    if (value === undefined || value === "" || value === false) return;
    search.push(`${key}=${encodeURIComponent(String(value))}`);
  };
  add("folder", params.folder);
  add("offset", params.offset);
  add("limit", params.limit);
  add("q", params.q);
  add("unread", params.unread);
  return search.length ? `?${search.join("&")}` : "";
}

/**
 * The message list path for a mode: cached search reads the local cache, browse and server
 * search read the live IMAP list. Paging uses the same helper with the next offset.
 */
export function messagesPath(mode: SearchMode, accountId: number, params: {
  folder?: string; offset?: number; limit?: number; q?: string; unread?: boolean;
}): string {
  const base = mode === "cached"
    ? `/mail/accounts/${accountId}/messages/cached`
    : `/mail/accounts/${accountId}/messages`;
  return `${base}${messagesQuery(params)}`;
}

/** GET/PUT /mail/cache: the effective cached-mail search window in months. */
export const CACHE_PATH = "/mail/cache";
export const CACHE_DEFAULT_MONTHS = 12;
export const CACHE_MONTH_CHOICES: readonly number[] = [3, 6, 12, 24];

/** The "Cache mail for search" select's options; 12 months is the default. */
export function cacheMonthOptions(): { value: string; label: string }[] {
  return CACHE_MONTH_CHOICES.map(months => ({
    value: String(months),
    label: months === CACHE_DEFAULT_MONTHS ? `${months} months (default)` : `${months} months`,
  }));
}

/** A stored or loaded month count, falling back to 12 when absent or not one of the choices. */
export function cacheMonthsOrDefault(value: unknown): number {
  const n = typeof value === "number" ? value : typeof value === "string" && value.trim() !== "" ? Number(value) : NaN;
  return CACHE_MONTH_CHOICES.includes(n) ? n : CACHE_DEFAULT_MONTHS;
}

/** The PUT /mail/cache body, or the form's error for a value outside 3, 6, 12 and 24. */
export function cacheMonthsBody(value: string | number): { months: number } | { error: string } {
  const months = typeof value === "number" ? value : Number(String(value).trim());
  if (!Number.isInteger(months) || !CACHE_MONTH_CHOICES.includes(months)) {
    return { error: "Choose 3, 6, 12 or 24 months." };
  }
  return { months };
}

/** Who a listed message is from: the display name, else the address, else unknown. */
export function messageFrom(row: { from_name: string | null; from_addr: string | null }): string {
  return row.from_name || row.from_addr || "Unknown sender";
}

/** One message named in Mail's own link, e.g. `#/mail?account=1&folder=INBOX&uid=42`. */
export type MailTarget = { accountId: number; folder: string; uid: number };

/** The link that opens one message in Mail. */
export function mailLink(target: MailTarget): string {
  return `/mail?${new URLSearchParams({
    account: String(target.accountId), folder: target.folder, uid: String(target.uid),
  })}`;
}

/** The message a Mail link names, or null when any part is missing or not a positive id. */
export function mailTarget(param: (name: string) => string | null): MailTarget | null {
  const accountId = Number(param("account"));
  const uid = Number(param("uid"));
  const folder = param("folder");
  return folder && Number.isInteger(accountId) && accountId > 0 && Number.isInteger(uid) && uid > 0
    ? { accountId, folder, uid } : null;
}

/** The server's `?unread=` reads "presence on" as true; anything else lists every message. */
export function isUnreadFilter(value: boolean | string): boolean {
  return value === true || value === "true";
}

// ---- Reader (MC-18, 04 §4.2 right pane): detail and attachment paths, sizes and labels. ----

/** `/mail/accounts/{id}/messages/{uid}` for the reader; the folder is escaped. */
export function messagePath(accountId: number, uid: number, folder: string): string {
  return `/mail/accounts/${accountId}/messages/${uid}?folder=${encodeURIComponent(folder)}`;
}

/** The Seen route: POST with `{folder, seen}` (04 §4.2, one STORE of the flag). */
export function messageSeenPath(accountId: number, uid: number): string {
  return `/mail/accounts/${accountId}/messages/${uid}/seen`;
}

/**
 * The direct download href, `/admin/api` prefix included: the browser sends the console's session
 * cookie, so it is a plain link with `download`, not the JSON `request` helper.
 */
export function attachmentHref(accountId: number, uid: number, index: number, folder: string): string {
  return `/admin/api/mail/accounts/${accountId}/messages/${uid}/attachments/${index}?folder=${encodeURIComponent(folder)}`;
}

/** The filename to show and save under: the stored one, else `attachment-<index>`. */
export function attachmentName(attachment: { index: number; filename: string | null }): string {
  const name = (attachment.filename ?? "").trim();
  return name || `attachment-${attachment.index}`;
}

/** A byte count as a person reads it: "512 B", "12.3 kB", "2.4 MB", "1.1 GB". */
export function humanSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return "—";
  if (bytes < 1000) return `${Math.round(bytes)} B`;
  const units = ["kB", "MB", "GB", "TB"];
  let value = bytes / 1000;
  let unit = 0;
  while (value >= 1000 && unit < units.length - 1) { value /= 1000; unit += 1; }
  return `${value.toFixed(1)} ${units[unit]}`;
}

/** The Mark read / Mark unread label: the opposite of the current unread flag. */
export function seenActionLabel(unread: boolean): string {
  return unread ? "Mark read" : "Mark unread";
}

// ---- Compose and Ask Postmaster (MC-19, 04 §4.3): paths, limits, addresses and the wire body. ----

/** The server's limits (mailsend/models.py): mirror exactly so a bad form shows a clear error. */
export const COMPOSE_MAX_ADDRESSES = 20;
export const COMPOSE_MAX_TEXT = 20_000;
export const COMPOSE_MAX_SUBJECT = 300;
export const ASK_MAX_INSTRUCTION = 1_000;

export type ComposeKind = "reply" | "reply_all" | "forward" | "new";

/** One plain address: an optional display name in quotes, `@`, a dotted domain; no spaces or CR/LF. */
const ADDRESS = /^("[^"]*"|[^\s@<>()",;:]+)@[^\s@<>()",;:]+$/;
const ADDRESS_WITH_NAME = /^(?:"[^"]*"|[\w .'-]+)\s*<([^<>]+)>$/;

/** The reply preview: the server-chosen recipients (D4), the subject and the quoted original. */
export function replyPreviewPath(accountId: number, uid: number, folder: string, all: boolean): string {
  return `/mail/accounts/${accountId}/messages/${uid}/reply-preview?folder=${encodeURIComponent(folder)}&all=${all ? "true" : "false"}`;
}

/** Preferences (the signature): GET and PUT the same path. */
export const PREFERENCES_PATH = "/mail/preferences";

/** POST /mail/accounts/{id}/send: one route for every kind (D4: no recipients on a reply). */
export function sendPath(accountId: number): string {
  return `/mail/accounts/${accountId}/send`;
}

/** POST /mail/accounts/{id}/messages/{uid}/ask-postmaster: Postmaster writes and sends at once (D3). */
export function askPath(accountId: number, uid: number): string {
  return `/mail/accounts/${accountId}/messages/${uid}/ask-postmaster`;
}

/** POST …/draft-reply: Postmaster writes a suggested reply; nothing is sent until the person sends it. */
export function draftReplyPath(accountId: number, uid: number): string {
  return `/mail/accounts/${accountId}/messages/${uid}/draft-reply`;
}

/** POST …/move {folder, to | to_folder}: Inbox, Archive, Junk, Trash or a named folder. */
export function movePath(accountId: number, uid: number): string {
  return `/mail/accounts/${accountId}/messages/${uid}/move`;
}

/** POST …/delete {folder, permanent}: to Trash, or for good when the person confirmed it. */
export function deletePath(accountId: number, uid: number): string {
  return `/mail/accounts/${accountId}/messages/${uid}/delete`;
}

export type MoveKind = "inbox" | "archive" | "trash" | "junk";

/** The toast after a move or delete: where the message went, in a few words. */
export function movedLine(result: { moved_to: string | null; deleted?: boolean }, kind?: MoveKind | "delete"): string {
  if (result.deleted || result.moved_to == null) return "Deleted for good";
  switch (kind) {
    case "archive": return "Archived";
    case "junk": return "Marked as junk";
    case "inbox": return "Moved to Inbox";
    case "trash":
    case "delete": return "Moved to Trash";
    default: return `Moved to ${result.moved_to}`;
  }
}

/** POST draft-reply's body: the guidance is optional (≤ 1 000 characters). */
export function draftBody(folder: string, instruction: string, replyAll: boolean): { body: AskBody } | { error: string } {
  const value = instruction ?? "";
  if (value.length > ASK_MAX_INSTRUCTION) return { error: `The guidance is longer than ${ASK_MAX_INSTRUCTION} characters.` };
  if (!folder) return { error: "This mail names no folder." };
  return { body: { folder, instruction: value.trim(), reply_all: replyAll } };
}

/**
 * The composer's title: what the form does, so the pane says why it opened.
 */
export function composeTitle(kind: ComposeKind): string {
  switch (kind) {
    case "reply": return "Reply";
    case "reply_all": return "Reply all";
    case "forward": return "Forward";
    default: return "New mail";
  }
}

/** True for a reply/reply_all: the recipients come from the server, never the form (D4). */
export function isReplyKind(kind: ComposeKind): boolean {
  return kind === "reply" || kind === "reply_all";
}

/**
 * A comma-separated list of plain addresses, trimmed and without duplicates; each entry's error
 * names the bad value. A display name (`Shop <news@shop.test>`) keeps its bare address. No commas
 * inside quoted names: the field is comma-separated (04 §4.3).
 */
export function parseAddresses(raw: string): { addresses: string[]; errors: string[] } {
  const addresses: string[] = [];
  const errors: string[] = [];
  for (const part of raw.split(",")) {
    const value = part.trim();
    if (!value) continue;
    const named = ADDRESS_WITH_NAME.exec(value);
    const address = named ? named[1].trim() : value;
    if (!ADDRESS.test(address)) { errors.push(`"${value}" is not a mail address.`); continue; }
    const key = address.toLowerCase();
    if (!addresses.some(entry => entry.toLowerCase() === key)) addresses.push(address);
  }
  return { addresses, errors };
}

export type ComposeBody = {
  kind: ComposeKind;
  folder?: string;
  uid?: number;
  to?: string[];
  cc?: string[];
  bcc?: string[];
  subject?: string;
  text: string;
};

export type ComposeInput = {
  kind: ComposeKind;
  folder?: string;
  uid?: number;
  /** The typed addresses for forward/new; ignored for a reply (D4). */
  to?: string;
  cc?: string;
  bcc?: string;
  subject: string;
  text: string;
};

/**
 * The POST /send body, or the form's errors: every kind sends `text`; a reply/reply_all sends
 * `kind`, `folder` and `uid` and NEVER `to`/`cc`/`bcc` (D4); forward/new send the typed arrays,
 * with empty cc/bcc and a blank subject left out; a new mail needs a subject and a forward needs
 * a "to". Limits mirror the server: 20 addresses in total, text ≤ 20 000, subject ≤ 300.
 */
export function composeBody(input: ComposeInput): { body: ComposeBody } | { errors: string[] } {
  const errors: string[] = [];
  const text = input.text ?? "";
  const subject = (input.subject ?? "").trim();
  if (text.length > COMPOSE_MAX_TEXT) errors.push(`The text is longer than ${COMPOSE_MAX_TEXT} characters.`);
  if (subject.length > COMPOSE_MAX_SUBJECT) errors.push(`The subject is longer than ${COMPOSE_MAX_SUBJECT} characters.`);
  if (subject.includes("\n") || subject.includes("\r")) errors.push("The subject must be one line.");

  if (isReplyKind(input.kind)) {
    if (input.uid == null || !input.folder) errors.push("This reply names no mail to answer.");
    if (errors.length) return { errors };
    return { body: {
      kind: input.kind,
      folder: input.folder,
      uid: input.uid,
      ...(subject ? { subject } : {}),
      text,
    } };
  }

  const to = parseAddresses(input.to ?? "");
  const cc = parseAddresses(input.cc ?? "");
  const bcc = parseAddresses(input.bcc ?? "");
  errors.push(...to.errors, ...cc.errors, ...bcc.errors);
  const total = to.addresses.length + cc.addresses.length + bcc.addresses.length;
  if (total > COMPOSE_MAX_ADDRESSES) errors.push(`At most ${COMPOSE_MAX_ADDRESSES} addresses in total across To, Cc and Bcc.`);
  if (to.addresses.length === 0 && !to.errors.length) errors.push("Enter at least one address in To.");
  if (input.kind === "forward" && (input.uid == null || !input.folder)) errors.push("This forward names no mail to send.");
  if (input.kind === "new" && !subject) errors.push("A new mail needs a subject.");
  if (errors.length) return { errors };
  return { body: {
    kind: input.kind,
    ...(input.kind === "forward" ? { folder: input.folder, uid: input.uid } : {}),
    to: to.addresses,
    ...(cc.addresses.length ? { cc: cc.addresses } : {}),
    ...(bcc.addresses.length ? { bcc: bcc.addresses } : {}),
    ...(subject ? { subject } : {}),
    text,
  } };
}

export type AskBody = { folder: string; instruction: string; reply_all: boolean };

/** POST ask-postmaster's body, or the form's error: an instruction is needed, ≤ 1 000 characters. */
export function askBody(folder: string, instruction: string, replyAll: boolean): { body: AskBody } | { error: string } {
  const value = instruction ?? "";
  if (!value.trim()) return { error: "Tell Postmaster what to say." };
  if (value.length > ASK_MAX_INSTRUCTION) return { error: `The instruction is longer than ${ASK_MAX_INSTRUCTION} characters.` };
  if (!folder) return { error: "This mail names no folder." };
  return { body: { folder, instruction: value, reply_all: replyAll } };
}

/** The signature to start a text with: two line breaks before it, like a mail app; "" when blank. */
export function signatureSuffix(signature: string | null | undefined): string {
  const value = (signature ?? "").trim();
  return value ? `\n\n${signature}` : "";
}

/** Who a sent mail went to, for "Sent to …": To first, then Cc, else "(no recipients)". */
export function sentLine(sent: { to_addrs?: string[] | null; cc_addrs?: string[] | null }): string {
  const to = (sent.to_addrs ?? []).filter(Boolean);
  const cc = (sent.cc_addrs ?? []).filter(Boolean);
  const parts = [...to, ...(cc.length ? [`cc ${cc.join(", ")}`] : [])];
  return parts.length ? parts.join(", ") : "(no recipients)";
}

/** The server's 422 body of the reply preview: `{"detail":{"code":"no_reply_address",...}}`. */
export function errorCode(error: unknown): string | null {
  const detail = (error as { detail?: unknown })?.detail;
  const code = (detail as { code?: unknown })?.code;
  return typeof code === "string" ? code : null;
}

/** 03 §3.7: the words a coded error shows; a plain message passes through unchanged. */
export function sendErrorMessage(error: unknown): string {
  switch (errorCode(error)) {
    case "send_disabled": return "Sending mail is switched off on this server.";
    case "smtp_not_configured": return "This account has no outgoing mail server. Add it under Settings → Accounts.";
    case "rate_limited": return "You have sent a lot of mail in a short time. Try again later.";
    case "no_reply_address": return "This mail has no address to reply to.";
    case "compose_failed": return "Postmaster could not write a reply. Try again or write it yourself.";
    case "no_folder":
    case "same_folder":
    case "confirm_permanent": {
      const message = (error as { detail?: { message?: unknown } })?.detail?.message;
      return typeof message === "string" ? message : "The mail server refused that.";
    }
    case "smtp_auth_failed": return "The mail server refused the login.";
    case "smtp_refused_recipient": return "The mail server refused one of the addresses.";
    case "smtp_unreachable":
    case "smtp_timeout":
    case "smtp_tls_failed":
    case "smtp_rejected": return "The mail server could not send this message.";
    case "original_gone": return "That mail is no longer in the mailbox.";
    default: return error instanceof Error && error.message ? error.message : "Biflok is unavailable.";
  }
}

// ---- Sent tab and signature (MC-20, 04 §4.4/§4.5): list paths, labels and the preferences body. ----

/** One page of GET /mail/sent; the server caps `limit` at 100 and defaults to 50. */
export const SENT_PAGE_SIZE = 50;
export const SIGNATURE_MAX = 500;

/** The 03 §3.7 messages keyed by their code, shared by send errors and the Sent list. */
const CODE_MESSAGES: Record<string, string> = {
  send_disabled: "Sending mail is switched off on this server.",
  smtp_not_configured: "This account has no outgoing mail server. Add it under Settings → Accounts.",
  rate_limited: "You have sent a lot of mail in a short time. Try again later.",
  no_reply_address: "This mail has no address to reply to.",
  compose_failed: "Postmaster could not write that reply. Nothing was sent.",
  smtp_auth_failed: "The mail server refused the login.",
  smtp_refused_recipient: "The mail server refused one of the addresses.",
  smtp_unreachable: "The mail server could not send this message.",
  smtp_timeout: "The mail server could not send this message.",
  smtp_tls_failed: "The mail server could not send this message.",
  smtp_rejected: "The mail server could not send this message.",
  original_gone: "That mail is no longer in the mailbox.",
};

/** A stored error code as the words 03 §3.7 shows; an unknown code is shown as-is. */
export function sentErrorText(code: string | null | undefined): string | null {
  if (!code) return null;
  return CODE_MESSAGES[code] ?? code;
}

/** The Send kind as a person reads it in the Sent list. */
export function sentKindLabel(kind: string): string {
  switch (kind) {
    case "reply": return "Reply";
    case "reply_all": return "Reply all";
    case "forward": return "Forward";
    case "new": return "New mail";
    default: return kind || "—";
  }
}

/** Where a sent mail came from (02 §2.1's closed set), with an unknown value kept readable. */
export function sentOriginLabel(origin: string): string {
  switch (origin) {
    case "console": return "Console";
    case "android": return "Android";
    case "matrix": return "Matrix";
    case "chat": return "Chat";
    case "voice": return "Voice";
    default: return origin ? origin.charAt(0).toUpperCase() + origin.slice(1) : "—";
  }
}

/** Who wrote the sent mail: the person or Postmaster. */
export function sentComposedBy(composedBy: string): string {
  if (composedBy === "postmaster") return "Postmaster";
  if (composedBy === "person") return "Person";
  return composedBy || "—";
}

/** The Sent row's status badge label. */
export function sentStatusLabel(status: string): string {
  switch (status) {
    case "sent": return "Sent";
    case "failed": return "Failed";
    case "refused": return "Refused";
    default: return status ? status.charAt(0).toUpperCase() + status.slice(1) : "—";
  }
}

/** The Sent row's status badge tone. */
export function sentStatusTone(status: string): "ok" | "warn" | "bad" | "muted" {
  switch (status) {
    case "sent": return "ok";
    case "failed": return "bad";
    case "refused": return "warn";
    default: return "muted";
  }
}

/** The PUT /mail/preferences body: whitespace-only clears the signature; text is kept as typed. */
export function signatureBody(signature: string): { signature: string } {
  const value = (signature ?? "").slice(0, SIGNATURE_MAX);
  return { signature: value.trim() ? value : "" };
}

/** A sent row's `created_at` for the When column: the local date and time, else an em dash. */
export function sentWhen(at: string | null | undefined): string {
  if (!at) return "—";
  const ms = Date.parse(at);
  if (!Number.isFinite(ms)) return at;
  return new Date(ms).toLocaleString();
}
