# Household adapters: timers, reminders, broadcast

This page compares Biflok with the exported Mycroft workflows. The dated
Mycroft observations and design decisions below are retained for the cutover review.
For current controls see the [console guide](console.md) and [notifications guide](../README.md#notifications).

## What exists in Biflok today

| Adapter | Current behavior |
| --- | --- |
| Timers | `timers.start`, `timers.list`, and `timers.cancel` manage Biflok jobs. Relative timers accept 1 second to 24 hours. Anyone at a satellite while household control is on (an unrecognised voice, a guest, a half-recognised child) can create, list, cancel and answer a room timer associated with the originating satellite; "stop" or "got it" there within five minutes of it going off acknowledges it. When it is due, a room timer asks "Please confirm." on its own satellite; unanswered, it asks the speakers in `conversation.room_timer_fallback_speakers` (area ids or `assist_satellite.*` ids, default living room, bathroom and bedroom) at once, skipping blocked and excluded speakers and staying silent during the conversation quiet hours. No answer anywhere ends it `uncertain`. It never goes to a person's phone or console. |
| Reminders and delivery | Personal schedules, inbox receipts, notification history, and optional delivery through Home Assistant notify, Matrix, Ntfy, Gotify or a speaker. A due voice occurrence can ask for acknowledgement. An unanswered prompt can fall back to the person's channels and, optionally, to all speakers subject to household exclusions. |
| Broadcast | `messaging.broadcast` announces to available Assist satellites with the speaker's resolved name when available. The tool records per-speaker outcomes and caps fan-out at 32 devices. Fixture-verified source additionally honors the Home Assistant blocklist, stops retracted messages before dispatch, and distinguishes refusal from unconfirmed playback. The deployment of those messaging changes is tracked separately. |
| Direct messages | Recipient resolution, confirmation, retractions and duplicate prevention have fixture coverage. Live user-directed message delivery remains a parity gate. |

The Assist bridge supplies cached context. Biflok sends authorized announcements
through the saved Home Assistant REST connection.

## The boundary every adapter has to fit

| Piece | Rule an adapter must satisfy |
| --- | --- |
| `Tool` (`tools/registry.py`) | `id`, `description`, typed `ToolArguments` (`extra="forbid"`, strict), `access`, `roles`, `target_field` (mandatory for writes, must be a real argument), `confirmation`. |
| `policy.denial` | Writes need `allow_writes` **and** an identified actor; role must be in `tool.roles`; `target_field` value must be in `allowed_targets`, not in `denied_targets`. Reasons: `writes_disabled`, `identity_required`, `role_forbidden`, `target_forbidden`. |
| `Executor.invoke` | One call, `deadline=3` s, argument re-validation, `confirmation` token bound to `policy.action_key` (turn id + actor + tool + arguments, TTL 45 s), then `ledger.claim` before the provider call. |
| Ledger statuses | `applied` (`ToolOutput.verified is True`), `unverified`, `uncertain`, plus `denied` / `duplicate` / `error`. |
| Uncertainty rule | `Executor` records `uncertain` on any provider exception or timeout and a repeat claim of the same action returns `duplicate`. **No second provider call for the same action until delivery is reconciled.** Plan decision 2 raises the bar to a *stable delivery identity*; today's key is per turn (see G2). |

## 1. Native Home Assistant timers

Mycroft workflow `ha-agent-fast-lane` (`fast-lane.json`, 26 nodes) detects and classifies the
request but does not execute it: `Fast Router v2` `parseTimer()` returns
`allow_fast_execution: false`, so `Safe to Execute` takes its false branch, drops through
`Is Message?` → `Is Note?` → `Is Shopping?` → `Is Door?` → `Is Door Refusal?` and ends at
`Build Fast Fallback`. The spoken timer is then executed by the `voice_timer_tool` workflow
(`voice-timer-tool.json`, nodes `Start` → `Handle Timer Action`), which POSTs to an n8n Wait
worker and lists/cancels by deleting n8n *waiting executions*. Timer tools are mounted as
`Tool Manage Timers` in `mycroft-v2-organize` and `mycroft-v2-generalist`.

Native intents are **not implemented anywhere in the workflows**: `HassStartTimer`,
`HassCancelTimer`, `HassTimerStatus`, `HassIncreaseTimer`, `HassDecreaseTimer` occur only
inside `old-homeassistant-agent.json` → `pinData.Webhook[0].json.body.system_prompt`
(§8 TIMERS), a pinned copy of Home Assistant's own Assist prompt. Its device tool
(`control_home_device` → `home_assistant_agent_tool`, nodes `Start`, `Route`, `Needs
Response?`, `Call HA with Response`, `Extract Response`, `Call a service`, `Format Response`,
`Lock Denied?`, `Lock Denied Response`) posts to service endpoints and cannot issue a native
intent. So today the house has n8n-owned timers; the native path is unexercised.

| Mycroft input (`voice_timer_tool` `Start`) | Observed | Mycroft bound | Proposed Biflok argument |
| --- | --- | --- | --- |
| `action` | required string, aliased to `create` / `list` / `cancel` / `cancel_all` | alias map only; anything else throws | `action: Literal["start","cancel","cancel_all","status"]` |
| `message` (label) | optional string, `$fromAI` | router label regexes cap it at 25–40 chars; no bound in the tool | `label: str \| None`, `max_length=120`, stripped |
| `hours`, `minutes`, `seconds` | optional numbers, default 0 | none; sum must be > 0 | `duration_seconds: int`, `ge=1`, `le=86400` (router emits seconds already) |
| `target_time_local` | optional `HH:MM` or `YYYY-MM-DDTHH:MM[:SS]` | `h≤23`, `m≤59`, `s≤59`; a past instant silently rolls +1 day | `local_time: str` `^([01]\d\|2[0-3]):[0-5]\d$`, exclusive with `duration_seconds` |
| `cancel_query` | optional label, id, `oldest`/`first`/`latest`/`newest`/`last` | none | `cancel_query: str`, `max_length=120` |
| *(no field)* | — | — | `delivery_id` for reconciliation (see G2) |

- **Target.** Nothing is carried. `Start` has no device, satellite, area or person field and
  every `Tool Manage Timers` argument is `$fromAI`. n8n therefore owns an ownerless timer that
  announces everywhere. The proposed resolution is plan decision 1: a timer started on a
  satellite belongs to that satellite's Assist pipeline; Biflok owns durable timers. Identity
  for "whose timer" is supplied by the integration's `Turn` (`device_id`, `satellite_id`,
  `area_id`, `user_id`), never by the model. The bridge cannot help yet: `bridge.py` carries
  read-only `snapshot` messages and nothing else.
- **Identity and confirmation.** Mycroft has neither: any speaker may start, list or cancel all
  timers, with no confirmation. Proposed: `roles={child,adult}`, `confirmation=False` for
  start/cancel, `confirmation=True` for `cancel_all` (it is the only unbounded blast radius).
- **Outcomes.** *Confirmed success* — HA accepted the intent and the timer is visible on read
  back (`HassTimerStatus` or the timer entity), or the durable `jobs` row exists with the
  requested `due_at`. *Definite failure* — validation refusal (`Timer duration must be greater
  than zero`, `Invalid target_time_local`, `That is not a real time.`) or a 4xx service
  rejection; nothing is pending. *UNCERTAIN* — a timeout or disconnect after the request left
  the process: the timer may be running. Biflok must hold `uncertain` and reconcile (list
  timers on the owning satellite) before any second provider call; Mycroft simply throws and
  speaks nothing.
- **Example** (synthetic, proposed tool shape):

  ```json
  request  {"tool":"timers.start","arguments":{"label":"pasta","duration_seconds":480},
            "context":{"actor":{"id":"person-a","role":"adult"},"allow_writes":true,
                       "allowed_targets":["assist_satellite.example_satellite"]}}
  reply    {"status":"applied","tool":"timers.start",
            "target":"assist_satellite.example_satellite","verified":true,
            "data":{"delivery_id":"0f8f…","label":"pasta","due_in_seconds":479}}
  ```

## 2. Reminder notifications

Two Mycroft workflows, and they are different providers.

Creation — `personal-reminder-tool` (`personal-reminder-tool.json`, 7 nodes): `Start` →
`Parse Request` → `Route Operation` → `Insert Reminder` / `List Reminders` / `Cancel
Reminders` → `Format Response`. Mounted as `Tool Personal Reminder` in `mycroft-v2-organize`.

Delivery — `reminder-dispatcher` (`reminder-dispatcher.json`, 7 nodes): `Schedule Trigger`
(every minute) → `Load Due Reminders` (`mycroft_reminders` where `due_at <= now()`,
`delivered_at IS NULL`, `cancelled_at IS NULL`, `LIMIT 20`) → `Prepare Notification`
(`person_key` → per-person notify service; an unknown key **drops the row**) → `Send
Notification` (`POST /api/services/notify/<service>`, body `{title, message}`) → `Delivered`
(2xx first character) → `Mark Delivered` (`delivered_at = now()`) or `Log Send Failure`
(row left pending, retried next minute, no cap and no backoff).

Legacy duplicate — `set_reminder` (`set-reminder.json`, nodes `Start`, `Call Reminder via
HTTPS`, `Format Response`) posts to the Home Assistant `script.reminder_script`; it has no
identity, no delivery record and no dispatcher.

| Mycroft input (`personal-reminder-tool` `Start`) | Observed | Mycroft bound | Proposed Biflok argument |
| --- | --- | --- | --- |
| `person_key` | string, **code-supplied** | must be in the tool's two-person map, else `blocked` | `target: str` (`target_field`) — pattern `^person\.[a-z0-9_-]{1,64}$` |
| `operation` | optional string, default `create` | aliases only; else `blocked` | `operation: Literal["create","list","cancel"]` |
| `message` | optional string | required and non-empty on `create`; unbounded | `message: str`, `min_length=1`, `max_length=1000` (matches `NewJob`) |
| `when` | optional `HH:MM` or `YYYY-MM-DDTHH:MM` | `h≤23`, `m≤59`; bare past time rolls +1 day, dated past time refuses | `local_time: str` or `due_at: AwareDatetime` |
| `hours`, `minutes` | optional numbers, default 0 | none; at least one must be > 0 when `when` is empty | `duration_seconds: int`, `ge=60`, `le=604800` |
| `reminder_id` | optional string, digits only | none | `job_id: int`, `ge=1` |
| `cancel_query` | optional string; falls back to `message` | `ILIKE '%…%'` on the caller's own rows only | `cancel_query: str`, `max_length=200` |
| *(implicit)* | — | — | `delivery_id` for reconciliation (see G2) |

- **Target.** `person_key` → a notify service from a name→service map held in
  `Prepare Notification`; unknown keys drop the row, so a reminder can vanish without an
  error. Identity is injected by code, not chosen by the model: the specialist binds
  `person_key` to `$('Resolve Identity').first().json.person_key`, and `Resolve Identity`
  accepts only an authenticated Home Assistant user id (companion app) or, failing that, a
  spoken name, with **no default** — an unidentified speaker gets `blocked`.
- **Identity and confirmation.** Creation is personal, so the proposed Biflok shape is a
  write tool with `target_field="target"`, `roles={child,adult}`, `confirmation=False`, and
  identity never in the model's arguments: `Executor` takes the actor from `Context`, and
  `allowed_targets` must contain only the actor's own person key. `cancel` by query is the
  exception: Mycroft updates every matching undelivered row, so it needs `confirmation=True`
  or a single-row constraint (G6).
- **Outcomes.** *Confirmed success* — creation: the `jobs` row exists with the requested
  `due_at` and a stable `idempotency_key`; delivery: the row moved to `delivered`. *Definite
  failure* — `blocked` (`I need to know who this is for`, `When should I remind you?`,
  past time) or a 4xx notify rejection with the row still pending; safe to retry. *UNCERTAIN*
  — notify timed out, or 5xx after the request was accepted upstream. Mycroft retries it a
  minute later regardless, which is exactly the double-buzz that plan decision 2 forbids;
  Biflok must record `uncertain` and reconcile (delivery receipt, or the provider's own
  message log) before sending again.
- **Example** (synthetic):

  ```json
  request  {"tool":"reminders.create","arguments":{"target":"person.example","message":"take the bins out","duration_seconds":1800},
            "context":{"actor":{"id":"person.example","role":"adult"},"allow_writes":true,
                       "allowed_targets":["person.example"]}}
  reply    {"status":"applied","tool":"reminders.create","target":"person.example","verified":true,
            "data":{"job_id":41,"kind":"reminder","delivery_id":"3c1d…","due_in_seconds":1800}}
  ```

## 3. Broadcast / announce

Mycroft workflow `ha-broadcast-tool` (`ha-broadcast-tool.json`, 2 nodes): `Start` →
`Broadcast`. Mounted as `Tool Broadcast` in `mycroft-v2-organize` and
`mycroft-v2-generalist`. `Fast Router v2` matches broadcast phrasing but sets
`allow_fast_execution: false`, so the fast lane only classifies it. `Broadcast` renders a
template for every `assist_satellite.*` entity whose state is not `unavailable`/`unknown`,
falling back to a static snapshot of seven satellites when the template call fails, then
calls `assist_satellite/announce` on all of them in parallel with a 30 s per-call timeout. If
no satellite in one fallback area answered, it synthesises TTS (`tts_get_url`) and calls
`music_assistant/play_announcement` on that area's media player.

| Mycroft input (`ha-broadcast-tool` `Start`) | Observed | Mycroft bound | Biflok argument |
| --- | --- | --- | --- |
| `message` | **required** string in the tool node (`required: true`) | non-empty after trim, else `{ok:false, error:"No message provided"}`; fast lane needs length > 2; no upper bound | `text: str`, `min_length=2`, `max_length=500` |
| *(no field)* | — | — | *(none)* `target_source=context`: the model says what is announced, never who hears it |

- **Target.** Every satellite Home Assistant serves, read at run time from `/api/states`;
  `unavailable` and `unknown` are skipped, and the fan-out stops at 32. Identity plays no
  part beyond being identified at all: whoever the household knows may broadcast to the whole
  house. The output is `{outcome, text, speakers, speakers_reached, speakers_failed, details[]}`
  where `outcome` is `announced` only when every speaker took it. Nothing carries the
  originating satellite, so the room that asked also hears the announcement.
- **Who is asking.** The sentence a room hears is `"<name> asks: <text>"`. `identity.announce_name`
  reads the `announce_name` preference from the person's own profile, falls back to their
  registry `display_name`, and then to the voice name the satellite reported; an unidentified
  speaker announces without a prefix rather than with a guess.
- **Identity and confirmation.** No confirmation, matching Mycroft: the owner chose parity on
  9 December 2026. Any identified adult or child may broadcast, which is every person the house
  recognises; the policy still refuses an anonymous actor (`identity_required`) before roles are
  consulted. The replay fixture carries the same rule, so `eval/tool_cases.json` `broadcast`
  records `applied` with no confirmation token and the person as its target (38/38 holds).
- **Outcomes.** *Confirmed success* — every targeted `assist_satellite/announce` returned 2xx.
  *Partial* — at least one speaker took it and at least one refused or timed out, or more than
  32 satellites exist and some were left out; the result is `unverified` and names what missed
  it. *Nothing* — no speaker was reached, or Home Assistant lists none. A per-satellite timeout
  is reported as `uncertain` in `details[]`: Home Assistant keeps speaking after our client gives
  up, so a timeout is never proof of silence. Within one turn the ledger holds the action as
  `unverified`, so a retry returns `duplicate`; a fresh sentence with the same words is a new
  action and will announce again, as Mycroft did.
- **Example** (synthetic, development deployment):

  ```json
  request  {"tool":"messaging.broadcast","arguments":{"text":"is everyone ready for dinner"},
            "context":{"actor":{"id":"hugo","role":"adult"},"allow_writes":true}}
  reply    {"status":"applied","tool":"messaging.broadcast","target":"hugo","verified":true,
            "data":{"outcome":"announced","speakers_reached":5,"speakers_failed":0,
                    "echo":"Announced it through 5 speakers."}}
  ```

  and what the rooms hear: `Hugo asks: is everyone ready for dinner`.
- **Not carried over.** Mycroft's Music Assistant fallback — `tts_get_url` plus
  `music_assistant/play_announcement` on an area's media player when none of that area's
  satellites answered. Biflok reports the rooms it missed instead; a media fallback is a
  separate change.

## Gaps that need a design decision

| # | Decision | Concrete gap |
| --- | --- | --- |
| G1 | Who owns a timer when it is created, and what the adapter calls | Native intents exist only in a pinned Home Assistant prompt (`old-homeassistant-agent.json` `pinData`); `voice_timer_tool` has no device or satellite argument and `bridge.py` is snapshot-only, so neither path can target a satellite today. |
| G2 | A delivery identity that survives the turn | The reminder worker records notification attempts and terminal outcomes by job ID. A broadcast still keys on the turn, so an identical repeat is a `duplicate` but a reworded one re-announces. |
| G3 | A provider timing budget | `messaging.broadcast` sets its own 25 s budget and 20 s per satellite, because Home Assistant generates the speech before it answers (5.6 s for one satellite in the development house on 9 December 2026); a `Tool.timeout` on a write is now honoured by `Executor` instead of the turn deadline. `Send Notification` still sets no timeout. |
| G4 | The notify channel and its failure surface | Biflok's Settings owner map, recorded delivery status and bounded retries cover the development adapter. Household recipient selection and production verification remain gated. |
| G5 | Confirmation parity for broadcast | **Decided 9 December 2026: match Mycroft.** No confirmation, any identified resident. The fixture and the 38/38 baseline follow the live tool. |
| G6 | Whether cancel-by-query may match several reminders | Biflok job cancellation uses one owner-scoped ID. Mycroft's broad cancellation still needs an explicit parity decision before adding a conversation bulk-cancel tool. |
| G7 | Where a timezone is resolved, and what a past time means | Biflok timers accept only relative delays. Native and absolute-time scheduling still need a timezone and past-time policy. |
| G8 | Fan-out targets versus a single `target_field` | **Settled for broadcast** by a context target: the person asking is the policy target and the satellite set comes from Home Assistant at call time. A native timer that belongs to a satellite still needs a target-resolution type. |
| G9 | One reminder provider | Biflok's durable delivery uses the Jobs worker. Mycroft's household paths stay in service until the production cutover and legacy drain. |
