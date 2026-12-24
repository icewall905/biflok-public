# Personal assistant runtime

Biflok resolves authenticated speaker and console identities to an enabled person. The conversation pipeline binds personal tools to that person. The Me API resolves the caller independently for each request. A viewer can use their own routes, and an administrator can use the explicit `person` query parameter.

## Reminders and delivery

Schedules store the person's timezone and recurrence rule. The worker claims due rows with PostgreSQL row locks and advances each schedule in the same transaction that creates its reminder job. Each firing has an idempotency key derived from the schedule and occurrence. Reminders sent by a speaker can be acknowledged durably. A calendar-backed reminder mirrors a CalDAV event with a local-time recurrence and alarm.
Ranged agendas omit cancelled events and expand recurrence dates when the server returns an unexpanded series.

Delivery tries the schedule channel, the person's default, their enabled channels by priority, and then the configured legacy target. A Matrix room uses the person's connected Matrix account, with a stable transaction ID for retries.
A Matrix direct message uses the shared bot. Spoken acknowledgement can close delivery on the
originating satellite. If it receives no matched answer, the worker can try configured channels
and the optional all-speaker fallback, subject to the exclusion list. See [Home Assistant integration](home-assistant.md) for speaker routing and the read-only calendar fallback.

## The Matrix account

Biflok can hold its own Matrix account. The API process long-polls the homeserver from Settings, keeping its `since` token in `matrix_cursor` and one `matrix_seen` row per answered event, so a restart or a replayed batch answers nothing twice. A message runs through the same turn as a console or Home Assistant one and the answer returns to its room. Only a Matrix account an administrator linked to a person under People, or listed under Settings → Matrix, is read; a listed account with no person gets the plain assistant. A room with more than two members, or one the account data does not mark as a direct message, is answered only when the bot is mentioned and as a shared principal. The bot ships disabled with no token.

## Standing watches

The worker commits a due occurrence to `watch_queue` before advancing its schedule. A restarted worker can claim that occurrence. The run, watch state, notification job and removal of the queue entry share a transaction. The headless tool loop binds the watch to its owner. Administrators can configure each run's
time, requested model-output tokens, and tool calls in **Settings → Models & runtime →
Standing task limits**. The defaults are 60 seconds, 4,096 reserved output tokens, and six calls.
A denied retry or a reached limit can produce a `budget_exceeded` run without a notification.
A profile can have up to 20 active watches and 200 schedules. Mail watch cursors track the
account, folder and IMAP UID generation and rebase when that mailbox changes. Linked parcel
runs store distinct tracking updates, including status and estimated delivery date.

## Accounts and preferences

The API and worker share the deployment's encryption key. Connected account credentials are write-only. Person exports include account metadata alongside reminders, rules, watches and packages. An explicitly stated rule can become active when the speaker is recognized or verified. Other curator proposals wait for review. The optional morning brief follows the order of the person's configured sections and delivers through normal notification routing.


## Research and media

Web chat and Planner can queue public-source research. Results are owned by the initiating
person and can be reopened in Planner. Saved source links distinguish opened pages from
search results. The web flow stores its result in Biflok's private inbox.

PantryNanny tools bind to the requesting adult's connected account. Explicit PantryNanny
shopping requests keep that provider, while ordinary shopping requests use the household
list. Recipe-to-list writes use an ingredient preview, confirmation, and an availability
recheck.

Bundled animal sounds are served at stable catalog URLs. Administrator replacements live
in PostgreSQL and take priority over the bundled MP3 at the same URL.
