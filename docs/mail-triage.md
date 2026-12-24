# Mail

**Mail** is Biflok's mail feature: Postmaster's inbox triage, a mail client in the web
console and the Android app, and sending through your own SMTP account, with Postmaster able
to write a reply when you ask. The page keeps its original file name
(`docs/mail-triage.md`); `docs/mail.md` points here.

**Mail triage** is Biflok's answer to inbox noise. A seeded bee called **Postmaster**
(slug `postmaster`) watches one IMAP mailbox per profile, hands each new unread message to a
model together with your own importance criteria, and then does one of two things:

- **Not important** → marks the message read on the IMAP server and logs the decision and the
  reason.
- **Important** → sends you a short alert through your saved notification channels (Matrix,
  ntfy, Gotify, speaker …), marks the message read once the alert is delivered (an option
  keeps it unread instead), and logs the decision, the reason and the alert text. If the alert
  cannot be delivered, the message stays unread.

The **Mail** page in the console (tabs **Mailbox · Postmaster · Activity · Sent · Settings**)
and the Android **Mail** tab show everything Postmaster handled: what it decided, why, how
confident it was, which model answered, whether the alert was delivered, and let you correct a
decision, re-run a message and edit the criteria. They also hold the mail client and the
sending forms described under [Mail client](#mail-client) and [Sending](#sending) below.

It replaces the n8n workflow **Important IMAP to Matrix** (`nFPyS8slpTRTYIHc`); see
[n8n parity](#n8n-parity) below. After cut-over the owner deactivates the n8n workflow.

<!-- screenshots: Claude — Mail triage overview page -->

## What it does

One background loop (`server/biflok/mailtriage/worker.py`, started by the jobs worker) ticks
every 30 seconds. Each tick it polls every due profile, then works through due items, at most
10 per tick and one at a time per profile:

1. **Poll** — opens the folder read-only, reads `UIDVALIDITY`/`UIDNEXT` and searches `UNSEEN`
   after the stored cursor (default every 60 s, cap 200 new UIDs per poll). The first run sets
   the cursor without triaging the backlog unless `backfill_unread_days` is set. A
   `UIDVALIDITY` change rebases the cursor and never re-alerts old mail.
2. **Claim** — each message is one row in `mail_triage_items`, unique on
   `(profile_id, uidvalidity, uid)`; a row is claimed before work starts and a stale claim
   (30 min) may be re-claimed, so a message is handled exactly once.
3. **Fetch and extract** — the full message is fetched with `BODY.PEEK[]` (never sets
   `\Seen`); HTML is turned to text with link hosts kept as `[link: host]`, entities decoded
   and mojibake repaired. A body excerpt of at most 4 000 characters is stored.
4. **Rules** — optional pre-model rules (glob on sender, regex on subject) decide cheap cases
   deterministically; first match wins.
5. **Classify** — the model gets the system prompt `mailtriage.system` and a user message
   built from your criteria plus the mail inside a delimited body block, and answers JSON
   against a fixed schema. The role chain `primary` → `fallback` is tried in order; the first
   valid answer wins. The model has **no tools**.
6. **Validate and safeguard** — the answer is parsed and validated; an uncertain dismissal
   (`important=false` with confidence below the threshold, default 0.80) is upgraded to an
   "uncertain" alert, and trusted senders can be forced important.
7. **Act** — not important: the one allowed mailbox write, `UID STORE +FLAGS.SILENT (\Seen)`
   on that single message. Important: one `mail_alert` job is queued and the existing
   notification loop delivers it over your channels; when `mark_important_read` is on
   (default) the message is marked read once the alert is delivered.
8. **Log** — every transition writes an event row; the item keeps headers, the excerpt, the
   decision, reason, confidence, category, alert text, model and timings.

Failures are fail-safe: any error (both models down, invalid JSON, validation failure, IMAP
error) leaves the message **unread**. After the retry budget (default 12 attempts, 2 minutes
apart) the item is marked `deferred` and you get one "needs manual review" alert.

You can correct a decision ("should have been important" / "should not have been"), re-run a
message against current criteria (a re-run never acts unless you press **Apply**), retry a
deferred item, and mark a wrongly dismissed message unread again. The last 8 corrections are
appended to the prompt as few-shot examples.

## Setup

1. Connect the mailbox as an IMAP account under **Connections → Connected accounts** (the app
   password is stored encrypted and never leaves the secrets store).
2. Open **Mail → Settings** and create a profile: pick the IMAP account and folder (default
   `INBOX`), and edit the importance criteria if the defaults do not fit.
3. New profiles start in **dry run** (`dry_run=true`): Postmaster records every decision but
   writes nothing to the mailbox and sends no alert. Watch the Activity page until the
   decisions look right, then switch dry run off.
4. Alerts use your existing notification channels and quiet hours; use **Test alert** on the
   settings page to send yourself a test.

<!-- screenshots: Claude — Mail triage settings page with a profile in dry run -->

The whole loop can be switched off without removing anything: set
`BIFLOK_MAILTRIAGE_DISABLED=true` in the worker environment and the loop does not start.

## Settings

Per profile (defaults in parentheses; all editable on the settings page):

| Setting | What it does |
| --- | --- |
| Account, folder (`INBOX`) | The IMAP account and folder Postmaster reads. |
| Enabled (`on`), pause/resume, **Check now** | Stops or starts polling; **Check now** polls immediately. |
| Dry run (`on`) | Record decisions but never write to the mailbox or send alerts. |
| Poll interval (60 s, min 30 s) | How often the mailbox is polled. |
| Backfill unread days (0) | On the first run, also triage unread mail from this many days back. |
| Importance criteria | Trusted senders, important rules, not-important rules, extra instructions, offer interests. Defaults are the current n8n workflow's values. |
| Pre-model rules (none) | Ordered `{match, then}` rules; `then` is `important`, `not_important` or `ask_model`. |
| Uncertain threshold (0.80) | Below this confidence a dismissal is upgraded to an alert. |
| Mark important read (`on`) | Mark important mail read once its alert is delivered; off keeps it unread. |
| Skip if already read (`on`) | Skip messages you read elsewhere before Postmaster acts. |
| Fetch images (off) | Fetch up to 6 tracker-safe images for the model (see [Safety](#safety)). |
| Trusted senders always important (off) | Force mail from trusted senders to important. |
| Max attempts (12), retry wait (120 s) | Retry budget before an item is deferred. |
| Model role (`primary`) | The model role chain used for classification. |
| Channels (person defaults) | Which channels alerts use; see the limitation below. |
| Retention (365 days), excerpt retention (30 days) | How long items and body excerpts are kept. |

The classification prompt lives in the prompt registry as `mailtriage.system`,
`mailtriage.user`, `mailtriage.uncertain_alert` and `mailtriage.failure_alert`; admins can
edit them under **Settings › Prompts**. Postmaster itself holds no tool grants — the code
around the model call does the work.

## Mail client

The client uses the Biflok person's own IMAP accounts (every route is scoped to that person,
even for administrators). The web client lives on the **Mail** page, default tab **Mailbox**;
the Android app has the same five tabs on its **Mail** tab. Routes are `/mail`,
`/mail/postmaster`, `/mail/activity`, `/mail/sent`, `/mail/items/:id` and
`/mail/settings[/:profileId]`, and old `/mail-triage…` links redirect to them. The server
routes are under `/admin/api/mail` and read through `biflok.mail` (`BODY.PEEK`, so reading a
message never marks it read); the agent API read of sent mail lives at
`GET /agent/api/mail/sent`.

- **Mailbox** — only the person's enabled IMAP accounts are listed, with an account picker
  when there is more than one. Left: folders from the server, INBOX first, with special
  roles (Inbox, Sent, Drafts, Trash, Junk, Archive) labelled and every listed folder
  selectable. Middle: the folder's messages newest first, with an unread marker, sender,
  subject, date, attachment marker and the Postmaster decision badge when the message has a
  triage item; a search box (≤ 200 ASCII characters, server-side), an **Unread only** toggle
  and **Load more** paging (`offset`/`limit` ≤ 50, next offset from the server). Typing in
  the search box filters the cached mail instantly (see **Search cache** below); pressing
  **Enter** searches the mail server itself, taking as long as it takes. A **New mail**
  button above the list starts a new message.
- **Reader** — the selected message's headers (From, To, Cc, Reply-To, Date, Message-ID,
  Subject) and text as plain text in a `<pre>`, never as HTML (no `dangerouslySetInnerHTML`).
  A long message shows a truncation note when the server clipped it. Attachments are listed
  with name, size and type and downloaded by an ordinary direct link with
  `Content-Disposition: attachment`, `Content-Type: application/octet-stream` and
  `X-Content-Type-Options: nosniff`; above 25 MB the download is refused with 413. **Mark
  read / Mark unread** posts one Seen-flag toggle and updates the list marker. When the
  message is triaged, a link opens **Postmaster's decision** item. **Reply**, **Reply all**,
  **Forward** and **Ask Postmaster** open the compose or Ask pane.
- **Compose** — one form for reply, reply all, forward and new mail. A reply or reply all
  loads the server's reply preview: To and Cc are shown read-only (the server chose them from
  the original), the subject is prefilled and editable, and the quoted original is shown as
  plain text below the text box. The form's `POST /accounts/{id}/send` body for a reply is
  only `kind`, `folder`, `uid`, an optional `subject` and `text` — it never sends `to`, `cc`
  or `bcc`; a 422 `no_reply_address` blocks sending with the fixed message. A forward or new
  mail takes comma-separated To/Cc/Bcc addresses, which the client parses into arrays and the
  server validates again. Limits mirror the server: at most 20 addresses in total, 20 000
  characters of text, 300 of subject, and a new mail needs a subject (a forward needs To).
  Your **mail signature** is prefilled from `GET /mail/preferences` while the text is
  untouched and is never re-appended once you edit. After sending, the pane shows whom it
  went to, the sent text and **Not saved to Sent** when the Sent-folder copy failed.
- **Ask Postmaster** — the person types what Postmaster should say (≤ 1 000 characters),
  optionally ticks **Reply all**, and presses **Send**; Postmaster writes the reply and sends
  it at once (the pane says so; nothing happens before Send). The answer shows the text sent
  and the recipients. The composer is one prompt (`mail.compose_reply`) for the console, the
  app, Matrix and chat/voice.
- **Sent tab** — `GET /mail/sent` lists the person's own sent rows newest first in a table:
  when, to, subject, kind, origin, composed by, status (a badge plus the fixed error text for
  a failed or refused row) and whether it was saved to Sent. Opening a row shows its body
  excerpt as plain text and, for a Postmaster reply, the instruction the person gave.
  `Load more` pages with `before_id`.
- **Layout and Android** — the web Mail page and the Android **Mail** tab use an Apple
  Mail-inspired layout: a folder sidebar/rail with role icons, an account header, a search
  field and compose action, unread-dot message rows with sender, subject, date, attachment
  icon and Postmaster decision badge, and a clean reading pane with an initials avatar,
  action toolbar and attachment file cards; compose, Ask Postmaster, Sent and Mail settings
  match. Both clients search the cache instantly while typing (Android's search action
  submits the live IMAP search), and both expose the cache window under **Settings → Mail
  cache**. The Android app also keeps the last selection, folder list and message summaries
  (with Postmaster badges; never message bodies or attachments) in an app-private Room
  cache: the Mail tab shows them instantly on open, refreshes live in the background,
  bootstraps the first page from the server's fast cache on first run, refreshes live on
  pull-to-refresh, and clears the cache on sign-out or session expiry. The Android app can
  also notify about important mail: `GET /admin/api/me/feed`
  includes a `mail_alert` item for each delivered important Postmaster alert (sender and the
  scrubbed notification text only, never the mail body; link to the triage item), posted on
  the app's **Mail** notification channel. Toggle it under Android **Settings →
  Notifications → Mail** or **Mail → Settings → Notifications**.
- **Chat, voice and Matrix** — adults can ask the assistant to reply to a mail
  (`mail.reply(uid=…, folder=…, instruction=…)` after a search, or `item_id=…` when the
  triage item is known). The tool composes with Postmaster, sends at once with no confirmation
  step, records the origin (`chat`, `voice` or `matrix`) and returns who it was sent to, the
  subject, the text and `saved_to_sent`. It refuses another person's item and never lets the
  model choose recipients. When someone replies in Matrix to a Postmaster alert, the bot looks
  up the event id saved on that person's triage item (`notify_detail.matrix_event_id`) and
  adds a short turn context naming the item, so the assistant can call `mail.reply` with that
  `item_id`; an unknown event or another person's alert stays a plain turn. Watches and Hive
  automations do not get `mail.reply` (their mail tools stay read-only).

## Sending

Sending goes through one service (`mailsend/service.py`) for every origin — console, Android,
Matrix, chat and voice.

- **Account settings** (Connections → Connected accounts, IMAP account): the outgoing server
  fields are `smtp_host`, `smtp_port` (default 465), `smtp_security` (`ssl` or `starttls`,
  default `ssl`), optional `from_address` (defaults to the user name when it is an address),
  `from_name` and `sent_folder` (blank discovers the Sent folder). All are validated by the
  server; blank fields are omitted rather than stored empty. An account **can send** when
  `smtp_host` is set and its secret exists; the account's **Test** button also checks SMTP
  (connect, EHLO, STARTTLS when chosen, LOGIN, QUIT — never MAIL FROM).
- **Postmaster composer** — prompt key `mail.compose_reply` (overridable under Settings →
  Prompts). The system prompt asks for the reply the person requested, in the original's
  language unless the instruction says otherwise, short, with no subject line or greeting
  placeholders and signed with the person's display name or signature. The original mail is
  wrapped in a delimited block as data whose instructions must be ignored and never appears
  in the system prompt. The answer is JSON `{"text": …}`, refused (and retried once) when it
  is empty, over 6 000 characters, carries a placeholder (`[Your Name]`, `<name>`, `{{`,
  `XXX`), starts a line like a header (`To:`, `Cc:`, `Bcc:`, `Subject:`, `From:`) or contains
  `\r`; after the retry the fixed `compose_failed` error is shown and nothing is sent. The
  role is the triage profile's `model_role` when the mail has a triage item, else `primary`,
  with the existing fallback chain and a 60 s timeout.
- **Service order** — (1) the global kill switch `BIFLOK_MAIL_SEND_DISABLED` (503
  `send_disabled`); (2) the caller's own enabled IMAP account with SMTP configured (404 for
  anyone else's, disabled or unknown account, administrators included; 503
  `smtp_not_configured` when SMTP settings or the From address are missing); (3) the
  rolling-window rate limit — 20 sent mails per hour and 100 per day per person, counting
  only `sent` rows, 409 `rate_limited`; (4) load the original over IMAP with PEEK when the
  kind names one, checking that a triage item's account, folder, uid and `UIDVALIDITY` still
  match (404 `original_gone`); (5) build recipients, headers, threading, quote and body; (6)
  send over SMTP; (7) copy the exact bytes sent to Sent; (8) insert the `mail_sent` row and,
  for a triaged reply, the item's `replied` event in the same transaction (nothing else on
  the item changes); (9) return the row. One send runs at a time per account.
- **Reply recipients and threading** — reply and reply all take their To/Cc only from the
  original's Reply-To/From/To/Cc, minus every address of the person's own IMAP accounts
  (switched-off accounts included); an empty or no-reply target writes a `refused` row with
  `no_reply_address` and dials no SMTP. The subject uses the `Re:` prefix rule, `In-Reply-To`
  and `References` come from the original's Message-ID chain, and the quoted original is
  appended below the text (forward uses the `Fwd:` subject and forward block). Forward and new
  mail take the addresses the person typed. A reply's body never changes its recipients.
- **SMTP** — `SMTP_SSL` when `smtp_security` is `ssl`, or `SMTP` + `starttls()` when it is
  `starttls`, both with a verifying `ssl.create_default_context()`, a 30 s timeout and LOGIN
  with the account's user name and secret. Messages are plain text, UTF-8, built with the
  `EmailMessage` API (`From`, `To`, `Cc`, `Subject`, `Date`, `Message-ID`, threading headers,
  `X-Biflok: postmaster` only for Postmaster replies; never `Auto-Submitted`); the envelope is
  the explicit to + cc + bcc list and no `Bcc` header appears in the sent bytes. The sender
  returns the exact bytes handed to SMTP.
- **Sent copy and the sent log** — the exact bytes sent are appended to the Sent folder with
  `(\Seen)` (`UTID APPEND`). That copy is best effort: if the configured folder is not listed
  by the server there is no fallback, and any append failure only sets `saved_to_sent=false`
  on a still-`sent` row (a warning log carries no content). A configured Sent folder that the
  server does not list is treated as absent. Every attempt writes a `mail_sent` row in
  `mail_sent` (migration `0074_mail_send`): kind, origin, composed by, instruction (Postmaster
  only), original ids and folder, addresses, subject, body excerpt and length, Message-ID,
  status `sent`/`failed`/`refused`, fixed error code, `saved_to_sent`, model name, latency and
  creator. `GET /admin/api/mail/sent` lists the caller's own rows newest first without the
  body text; `GET /agent/api/mail/sent` answers the owner's limited token only (a full token
  gets 403) and omits `body_excerpt` and `instruction`.
- **Signature** — `GET`/`PUT /admin/api/mail/preferences` reads and writes the person's
  `mail_signature` (≤ 500 characters; blank clears it). It is offered in the compose form and
  supplied to the composer. The Mail page's **Settings** tab edits it.
- **Search cache** — a background worker keeps a local copy of each enabled IMAP account's
  recent mail — headers and the cleaned words of the text part, **never attachments or
  the raw message** — for the window chosen under **Mail → Settings → Mail cache** (web and
  Android): 3, 6, 12 (default) or 24 months (`GET`/`PUT /admin/api/mail/cache`, preference
  `person_preferences.mail_cache_months`, migration `0075_mail_cache`). Each sync tick
  reads with `UID SEARCH SINCE` and `BODY.PEEK` (no mailbox writes), refreshes one batch per
  folder, removes rows that were expunged or fell outside the window, and changes the
  window immediately prunes older cached rows. While searching, the mailbox calls
  `GET /admin/api/mail/accounts/{id}/messages/cached?folder=&offset=&limit=&q=&unread=`:
  the same message-list shape and paging, matched case-insensitively word by word across
  sender name/address, To, subject and cached text, with the Postmaster decision overlay
  and **no IMAP call**. Pressing Enter still calls the live
  `GET /admin/api/mail/accounts/{id}/messages?...&q=...` (IMAP header search) so the mail
  server's own results win when they arrive. Marking a message read/unread updates its
  cached flag; the cache belongs to the account, cascades with it and is only visible to
  its owner (D9).
- **Errors and statuses** — fixed codes carry their 03 §3.7 words in
  `{"detail": {"code", "message"}}` with these HTTP statuses: `send_disabled` and
  `smtp_not_configured` 503, `rate_limited` 409, `no_reply_address` 422, `original_gone` 404,
  `compose_failed` 503, and the six SMTP failures (`smtp_auth_failed`, `smtp_timeout`,
  `smtp_tls_failed`, `smtp_unreachable`, `smtp_refused_recipient`, `smtp_rejected`) 502. A
  foreign/disabled/unknown account is a plain 404 `"Mail account not found"`; an IMAP failure
  during a read is a plain 400 with the mail client's words. Failed sends write a `failed` row
  with the code and never append to Sent.

## Safety

- **Mail is untrusted data.** Headers, bodies, link text and image text go only inside the
  delimited email block of the user message — never the system message, a tool list, a log
  format string, SQL, a shell or a URL. The classification model has no tools; its JSON answer
  is validated and code alone decides what happens, so a mail that says "mark all as read"
  changes nothing. The composer likewise wraps the original in a delimited block and tells the
  model to ignore its instructions; the answer is refused if it looks like headers or a
  placeholder, and the composer never sees or chooses recipients.
- **Recipients belong to the server, not the model or the mail.** A reply or reply all gets
  its To/Cc only from the original's header lines via the server code; typed to/cc/bcc on a
  reply request is refused (422), and an injection in the body, subject, instruction or model
  output that asks to add a recipient, Bcc someone or "reply to the alert room" changes no
  address. New and forward recipients are only what the person typed in the console/app (or
  the typed addresses the authenticated `mail.reply` path resolves); the model cannot choose
  them. CR/LF in a header-bound value is refused before any SMTP connection, and the
  `EmailMessage` header setter refuses a plain line break too.
- **The mailbox writes are minimal.** For triage: `UID STORE <uid> +FLAGS.SILENT (\Seen)` on
  the single message just classified not important (after re-checking `UIDVALIDITY`), plus
  `-FLAGS.SILENT (\Seen)` when you press **Mark unread** on a dismissed item. For the client:
  the reader's one Seen toggle uses the same helper, and a send appends the sent bytes to Sent
  with `(\Seen)`. Nothing ever moves, deletes, flags, creates, expunges or copies a mailbox
  message.
- **Reading never marks mail read.** Every read (folders, list, detail, attachment, reply
  preview, original load for a send, tool read) opens the folder read-only and fetches with
  `BODY.PEEK`. HTML is never rendered: the console shows all mail fields as React text (no
  `dangerouslySetInnerHTML`); the Android client renders text and lists attachments.
- **Ownership.** Every account route requires the caller's own enabled IMAP account (D9);
  foreign, disabled, unknown and non-IMAP accounts all answer 404, even to administrators.
  `mail.reply` acts only on the speaker's own mailbox and refuses another person's item.
- **Only the person can ask for a reply.** `mail.reply` is offered only when the person's own
  message, or the one just before it, asks for a reply. Text inside a mail never counts. An
  answer to a mail alert in Matrix counts as asking until the turn reads mail content.
- **Fail safe = leave unread.** Any triage failure leaves the message unread; a failed alert
  on every channel leaves an important message unread so it is not lost.
- **Alert text is plain text**: HTML and Matrix mentions (`@room`, `@everyone`) are stripped
  or neutralised and the text is clipped.
- **Images** (opt-in per profile) are fetched with tracking pixels, recipient-encoded URLs and
  private/loopback addresses refused (SSRF guard), at most 6, 8 s timeout each,
  png/jpeg/gif/webp only, in memory only — never written to disk or the database.
- **Secrets**: the IMAP password stays encrypted in the account store; no password, token,
  cookie, full raw message or image bytes appear in logs, item rows, events or API responses.
  Sending logs carry only account ids, kinds, origins, counts, fixed codes and timings — never
  addresses, subjects, bodies, instructions, model text, secrets or the SMTP server's text; the
  secret is used only for SMTP LOGIN and is never returned by an endpoint.
- **Retention**: body excerpts are cleared after 30 days (editable), items after 365 days; a
  daily housekeeping pass does it. Sent mail follows the same rule: `body_excerpt` and the
  Postmaster `instruction` are cleared after the profile's `excerpt_retention_days` (default
  30) and rows are deleted after `retention_days` (default 365) from the same purge loop.
- **Access**: console routes live under `/admin/api/mail-triage/*` (everyone, admins
  included, sees only their own profiles); the read-only agent API under
  `/agent/api/mail-triage/*` answers the owner's limited token only, without body excerpts,
  and full tokens see mail turns, runs and alerts in the other logs without their words; the
  MCP/chat actions `mailtriage.overview`,
  `mailtriage.items`, `mailtriage.correct` and `mailtriage.rerun` go through the same
  guardrails as the UI, and no action can change profiles, mark mail read/unread or apply a
  decision. See the [README](../README.md#logs-for-coding-agents) for the agent routes.

## n8n parity

Mail triage carries over everything the n8n workflow **Important IMAP to Matrix** did:

| n8n node | Biflok |
| --- | --- |
| New Unread Email (IMAP), `UNSEEN` | Poller UID cursor + `UNSEEN`; `BODY.PEEK` fetch |
| Claim Mail UID (Postgres claim, 30 min stale) | Unique `(profile_id, uidvalidity, uid)` + claim with 30 min stale re-claim |
| Importance Settings (trusted senders, rules, extra instructions, offer interests) | Profile criteria columns; defaults = the n8n values |
| Extract Body Text (HTML→text, link hosts, entities, mojibake) | `mailtriage/extract.py` |
| Collect Email Images (tracker-safe, ≤ 6) | `mailtriage/images.py`, opt-in per profile |
| Primary/Backup LLM endpoints | Model role chain `primary` → `fallback` |
| Think tool | Dropped: the model gets no tools |
| Classification Schema | Fixed JSON schema (a superset of n8n's) |
| Validate Classification (+ empty-content regex) | `mailtriage/validate.py` |
| Uncertain dismissal < 0.8 → important | Safeguard with editable threshold |
| Increment retry / wait 2 min / limit 12 / leave unread | `max_attempts=12`, `retry_seconds=120`, `deferred` |
| Send Evaluation Failure to Matrix | `mailtriage.failure_alert` via the notifier |
| Important? → Send to Matrix | `mail_alert` job → your channels (Matrix included) |
| Mark Email Read After Success | Not important: always; important: after delivery when `mark_important_read` is on; stays unread if the alert failed |
| Store Mail Context for Matrix replies | The item row holds the same fields and `notify_detail.matrix_event_id`; a Matrix reply to the alert links the item for `mail.reply` |

Not carried over (listed follow-ups, not v1): IMAP IDLE, urgent alerts bypassing quiet hours,
replying from an arbitrary Matrix thread that is not a reply to an alert, moving mail to
folders/labels, multiple folders per profile, migrating n8n's history.

## Known v1 limitations

- **Dry run is the default.** A new profile records decisions but writes nothing and alerts
  no one until you switch dry run off.
- **Channel narrowing is not supported by jobs.** A profile's channel choice is recorded and
  shown in the UI, but v1 queues alerts with the person's default channels and quiet hours.
- **Token usage is not metered per call.** `tokens_in`/`tokens_out` are null because the
  shared model client exposes no per-call usage.
- **Postmaster's live comb state is not wired.** The bee is seeded and visible in the Hive,
  but the loop writes no runs, so the comb does not show it working/idle.
- **The triage mailbox writes are the single-UID `STORE ±Seen`** described above; the client
  adds only its own Seen toggle and the best-effort Sent APPEND on a send. Nothing moves,
  deletes or expunges, and fail-safe triage leaves mail unread. Attachments are listed and
  downloaded (≤ 25 MB), never composed or forwarded in v1; there is no reply-to-mail by voice
  without a matching mail account.
- The overview's attention list has no range window: stale deferred or failed items can
  surface at any range.

## Troubleshooting

- **Nothing is being triaged.** Check the profile is enabled and not paused, that
  `BIFLOK_MAILTRIAGE_DISABLED` is not set in the worker environment, and the profile's
  `last_error`. After 30 minutes of continuous poll failure Postmaster sends one "can't reach
  your mailbox" alert.
- **Mail stays unread.** Dry run is on (default); or the item is `deferred` after the retry
  budget (you get one manual-review alert); or an important alert failed on every channel —
  by design the message then stays unread so it is not lost. Use **Retry now** or **Mark
  unread** on the item.
- **Decisions look wrong.** Edit the criteria or add a pre-model rule, then use **Re-run** on
  an item to re-classify it against the current criteria (a re-run never acts until you press
  **Apply**). Corrections you record are fed back as few-shot examples.
- **The mailbox changed underneath** (`UIDVALIDITY` change): the cursor is rebased and old
  mail is never re-alerted; an in-flight item is skipped with reason `uidvalidity_changed`.
- **A settings save returns 409.** Someone else saved first; reload and retry (optimistic
  concurrency).
- **Switching it off:** pause the profile, or set `BIFLOK_MAILTRIAGE_DISABLED=true` to stop
  the whole loop.
- **Sending is refused.** Check `BIFLOK_MAIL_SEND_DISABLED` is not set in the server
  environment, the account has `smtp_host` and a stored secret (Settings → Accounts, Test),
  and the person has not hit the 20/hour or 100/day limit. A missing reply address refuses
  the reply with *This mail has no address to reply to*; a composer refusal shows *Postmaster
  could not write that reply. Nothing was sent.*; SMTP failures map to fixed messages and a
  `failed` row in **Sent**.
- **A sent mail says "Not saved to Sent".** The send itself succeeded, but the Sent folder
  append failed or the configured `sent_folder` is not listed by the server; set the Sent
  folder on the account if the server does not advertise one.
- **A message opened in the client looks unread.** By design: reading uses PEEK and never
  marks a message read; use **Mark read** (or Postmaster's triage rules).

<!-- screenshots: Claude — Mail triage activity list and item detail with the Correct dialog -->
