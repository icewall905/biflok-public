// Mail triage ("Postmaster") API shapes, mirroring mail-bee-plan/05-api.md and 02-data-model.md.
// Type-only where possible so views can borrow the shared unions without a runtime import.

export type DecisionKind = "important" | "not_important" | "upgraded" | "deferred" | "skipped" | "pending";

export type ItemState =
  | "new" | "processing" | "retry_wait" | "classified" | "done" | "deferred" | "skipped";

export type ItemAction = "marked_read" | "notified" | "notified_failed" | "dry_run" | "none";

export type UserVerdict = "important" | "not_important";

export type Category =
  | "security" | "financial" | "work" | "personal" | "health" | "appointment" | "delivery"
  | "infrastructure" | "marketing" | "newsletter" | "social" | "spam" | "other";

export type ProfileStatus = "active" | "paused" | "dry_run" | "error";

export type RuleMatch = { from: string } | { subject_regex: string };
export type RuleThen = "important" | "not_important" | "ask_model";
export type Rule = { match: RuleMatch; then: RuleThen };

export type ProfileAccount = { id: number; label: string; username: string; host: string };

export type Cursor = { uidvalidity: number | null; last_seen_uid: number | null };

export type Profile = {
  id: number;
  person_key: string;
  account_id: number | null;
  account: ProfileAccount | null;
  name: string;
  folder: string;
  enabled: boolean;
  dry_run: boolean;
  poll_seconds: number;
  backfill_unread_days: number;
  trusted_senders: string;
  important_rules: string;
  not_important_rules: string;
  extra_instructions: string;
  offer_interests: string;
  rules: Rule[];
  uncertain_threshold: number;
  mark_important_read: boolean;
  skip_if_read: boolean;
  fetch_images: boolean;
  trusted_always_important: boolean;
  max_attempts: number;
  retry_seconds: number;
  max_body_chars: number;
  model_role: "primary" | "fallback";
  channels: string[];
  retention_days: number;
  excerpt_retention_days: number;
  cursor: Cursor;
  last_poll_at: string | null;
  next_poll_at: string | null;
  last_error: string | null;
  error_since: string | null;
  outage_alerted: boolean;
  version: number;
  created_at: string;
  updated_at: string;
  created_by: string | null;
  status: ProfileStatus;
};

/** POST /profiles: an IMAP account of the owner, a name, and any optional field (05). */
export type ProfileCreate = {
  account_id: number;
  name: string;
  folder?: string;
  enabled?: boolean;
  dry_run?: boolean;
  poll_seconds?: number;
  backfill_unread_days?: number;
  trusted_senders?: string;
  important_rules?: string;
  not_important_rules?: string;
  extra_instructions?: string;
  offer_interests?: string;
  rules?: Rule[];
  uncertain_threshold?: number;
  mark_important_read?: boolean;
  skip_if_read?: boolean;
  fetch_images?: boolean;
  trusted_always_important?: boolean;
  max_attempts?: number;
  retry_seconds?: number;
  max_body_chars?: number;
  model_role?: "primary" | "fallback";
  channels?: string[];
  retention_days?: number;
  excerpt_retention_days?: number;
};

/** PUT /profiles/{id}: every field optional plus the required optimistic-lock `version`. */
export type ProfileUpdate = Partial<Omit<ProfileCreate, "account_id">> & {
  account_id?: number | null;
  version: number;
};

/** POST /profiles/{id}/poll: 202. */
export type PollQueued = { queued: true };

/** POST /profiles/{id}/test-alert. */
export type TestAlert = { job_id: number };

/** One row of GET /profiles/{id}/folders (IMAP LIST, read-only). */
export type Folders = string[];

/** One row of GET /profiles/{id}/recent. */
export type RecentMessage = { uid: number; date: string | null; from: string | null; subject: string | null; unread: boolean };

/** POST /profiles/{id}/test body: a recent message by UID, or a raw draft. */
export type TestRequest = { uid: number } | { raw: { from: string; subject: string; body: string } };

export type ItemSummary = {
  id: number;
  profile_id: number;
  /** The message's UID in its profile's folder; missing on a server from before it was sent. */
  uid?: number | null;
  received_at: string;
  sent_at: string | null;
  from_name: string | null;
  from_addr: string | null;
  subject: string | null;
  state: ItemState;
  decision: DecisionKind;
  important: boolean | null;
  upgraded: boolean;
  confidence: number | null;
  category: string | null;
  action: ItemAction | null;
  decided_by: string | null;
  model_name: string | null;
  corrected: boolean;
  user_verdict: UserVerdict | null;
};

export type ItemImage = { n: number; host: string; alt: string | null };

export type ItemDetail = ItemSummary & {
  headers: Record<string, string>;
  message_id: string | null;
  reply_to: string | null;
  to_addr: string | null;
  has_attachments: boolean;
  body_source: "text_plain" | "text_html" | "none" | null;
  body_excerpt: string | null;
  link_hosts: string[];
  images: { sent: ItemImage[]; skipped: Record<string, number> };
  notification: string | null;
  notify_detail: Record<string, unknown>;
  suspicious: boolean;
  reason: string | null;
  skip_reason: string | null;
  decisions: Classification[];
  events: ItemEvent[];
};

export type Classification = {
  id: number;
  item_id: number;
  at: string;
  kind: "initial" | "rerun";
  applied: boolean;
  important: boolean | null;
  confidence: number | null;
  category: string | null;
  reason: string | null;
  notification: string | null;
  suspicious: boolean;
  upgraded: boolean;
  decided_by: string | null;
  model_name: string | null;
};

export type ItemEvent = {
  id: number;
  item_id: number | null;
  profile_id: number;
  at: string;
  kind: string;
  detail: Record<string, unknown>;
};

export type OverviewProfile = {
  id: number;
  name: string;
  status: ProfileStatus;
  mailbox: string;
  last_poll_at: string | null;
  next_poll_at: string | null;
  last_error: string | null;
  dry_run: boolean;
};

export type OverviewTotals = {
  handled: number;
  important: number;
  not_important: number;
  upgraded: number;
  deferred: number;
  skipped: number;
  alert_failed: number;
  corrections: number;
  agreement_rate: number | null;
  median_latency_ms: number | null;
};

export type CategoryCount = { category: string; important: number; not_important: number };
export type TimelineBucket = { bucket: string; important: number; not_important: number };
export type TopSender = { from_addr: string; count: number; important: number };

export type Overview = {
  range: string;
  profiles: OverviewProfile[];
  totals: OverviewTotals;
  by_category: CategoryCount[];
  timeline: TimelineBucket[];
  top_senders: TopSender[];
  attention: ItemSummary[];
};

export type ItemFilters = {
  profile?: number;
  person?: string;
  decision?: DecisionKind;
  category?: string;
  action?: ItemAction;
  state?: ItemState;
  corrected?: boolean;
  q?: string;
  since?: string;
  until?: string;
  cursor?: string;
  limit?: number;
};

export type ItemPage = { items: ItemSummary[]; next_cursor: string | null };

export type TestResult = {
  important: boolean;
  confidence: number;
  category: string;
  reason: string;
  notification: string;
  suspicious?: boolean;
  upgraded?: boolean;
  decided_by?: string;
  model_name?: string | null;
};

export type Defaults = {
  criteria: {
    trusted_senders: string;
    important_rules: string;
    not_important_rules: string;
    extra_instructions: string;
    offer_interests: string;
  };
  settings: Record<string, unknown>;
};

// ---- Mail client (04 §4.2–§4.4): the read and send endpoints under /admin/api/mail (D11). ----

/** One row of GET /mail/accounts: the caller's enabled IMAP accounts. */
export type MailAccount = {
  id: number;
  label: string;
  address: string;
  can_send: boolean;
  sent_folder: string | null;
};

/** One row of GET /mail/accounts/{id}/folders; `special` is the role, e.g. "inbox" or "junk". */
export type MailFolder = { name: string; display: string; special: string | null };

/** The Postmaster's decision on a listed message, or null when it never saw it. */
export type MailTriage = { item_id: number; decision: DecisionKind; important: boolean };

/** One row of GET /mail/accounts/{id}/messages. Mail is untrusted: every field renders as text. */
export type MailMessage = {
  uid: number;
  folder: string;
  date: string;
  from_name: string | null;
  from_addr: string | null;
  to: string;
  subject: string;
  unread: boolean;
  has_attachments: boolean;
  triage: MailTriage | null;
};

export type MailMessagePage = { messages: MailMessage[]; next_offset: number | null };

/** One stored attachment of a message (GET /messages/{uid}: listed, never rendered inline, D8). */
export type MailAttachment = {
  index: number;
  filename: string | null;
  size: number;
  content_type: string | null;
};

/** GET /mail/accounts/{id}/messages/{uid}?folder: the whole message, read without marking it seen. */
export type MailMessageDetail = {
  uid: number;
  folder: string;
  uidvalidity: number | null;
  message_id: string | null;
  date: string | null;
  from: string | null;
  reply_to: string | null;
  to: string | null;
  cc: string | null;
  subject: string | null;
  text: string;
  text_truncated: boolean;
  attachments: MailAttachment[];
  unread: boolean;
  triage: MailTriage | null;
};

/** POST /mail/accounts/{id}/messages/{uid}/seen: the Seen flag after the one STORE. */
export type MailSeen = { unread: boolean };

/** GET …/reply-preview?folder&all: the server-chosen recipients (D4), subject and quoted original. */
export type MailReplyPreview = {
  to: string[];
  cc: string[];
  subject: string | null;
  quoted: string | null;
};

/** GET /mail/preferences: the person's signature (blank means none). */
export type MailPreferences = { signature: string | null };

/** GET/PUT /mail/cache: how many months of mail Mailbox search keeps cached locally. */
export type MailCacheMonths = 3 | 6 | 12 | 24;
export type MailCacheSettings = { months: number };

/** The four sends of POST /mail/accounts/{id}/send (02 §2.3). */
export type MailSendKind = "reply" | "reply_all" | "forward" | "new";

/**
 * The send body the console posts: a reply/reply_all names the original and takes NO
 * to/cc/bcc (D4); forward/new carry the addresses the person typed (04 §4.3).
 */
export type MailSendBody = {
  kind: MailSendKind;
  folder?: string;
  uid?: number;
  to?: string[];
  cc?: string[];
  bcc?: string[];
  subject?: string;
  text: string;
};

/** POST …/ask-postmaster (D3: Postmaster sends at once). */
export type MailAskBody = { folder: string; instruction: string; reply_all: boolean };

/** One stored sent mail: the 201 of send and ask-postmaster, and a GET /sent row. */
export type MailSent = {
  id: number | null;
  account_id: number | null;
  item_id: number | null;
  kind: MailSendKind;
  origin: string;
  composed_by: string;
  instruction: string | null;
  in_reply_to?: string | null;
  original_uid?: number | null;
  original_folder?: string | null;
  original_uidvalidity?: number | null;
  to_addrs: string[];
  cc_addrs: string[];
  bcc_addrs: string[];
  subject: string;
  text: string | null;
  body_excerpt?: string | null;
  body_chars?: number | null;
  message_id?: string | null;
  status: string;
  error: string | null;
  saved_to_sent: boolean;
  model_name?: string | null;
  latency_ms?: number | null;
  created_by?: string | null;
  created_at: string | null;
};
