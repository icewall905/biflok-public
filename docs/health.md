# Health bee (Hale)

Hale is Biflok's health coach. It reads and writes each person's own HealthHub data, answers in the
console and in a health Matrix room, runs scheduled routines, and keeps the principles, facts, goals,
journal and "about" text it coaches from. The Health page (web and Android) shows all of it.

## Connect a person

1. In HealthHub, mint one token per person with `agent_token_create`.
2. In Biflok, add a `healthhub` account under the person's Accounts: the HealthHub URL and the token.
3. Optional: add a `lifehub_mcp` account for the read-only Life Hub tools.
4. Open Health, fill in the profile and link a partner if there is one. A partner sees only what is
   marked shared.

## Routines

Every routine belongs to one person and is switched on, scheduled and dry-run on the Routines tab.

| Routine | What it does | Model |
| --- | --- | --- |
| `morning` | Logs a new weigh-in and sends the morning brief | yes |
| `evening` | Recomputes the day, saves the report, sends the review | yes |
| `dinner` | Proposes tomorrow's dinner; never sets it | yes |
| `insights` | Writes the eight dashboard notes | yes |
| `reminders` | Sends due reminders | yes |
| `cycle` | Cycle advice every day for the tracker's owner; logs the day by itself only while a period is running | yes |
| `track_guard` | Flags drift from goals; rules first, the model only words it | yes |
| `weekly` | Weekly review | yes |
| `meal_week` | Proposes next week's dinners; never sets them | yes |
| `lifehub_insights` | Morning and evening Life Hub insight | yes |
| `journal_summary` | Weekly journal summary | yes |
| `about_reflection` | Monthly revision of the "about" text, with history and revert | yes |
| `sync_garmin`, `sync_pebble` | Copy wellness and workouts into HealthHub | no |
| `finalise` | Recomputes recent days | no |

`morning`, `evening`, `dinner` and `meal_week` read the next seven days of the calendars the person shows in
Biflok. If those cannot be read the message still goes out, and Hale is told the week was not checked.

`sync_pebble` needs `BIFLOK_PEBBLE_TOKEN`, the Pebble Health API token, in the deployment environment.
Leave the two sync routines off while anything else (such as n8n) still writes the same data.
A mapped watch whose last night ended more than 36 hours ago is treated as no longer worn: Garmin's own
sleep, heart rate and HRV count instead. Life Hub keeps one insight per day for the household, so turn
`lifehub_insights` on for one person only.
On Matrix, Hale's messages arrive in Hale's own room with the person (`@bee_health`), which opens with the first
message; an answer there reaches Hale. See [Agents on Matrix](hive.md#agents-on-matrix).
`BIFLOK_HEALTH_DISABLED=true` stops the whole loop; `BIFLOK_HEALTH_DRY_RUN=true` writes no health data
or messages. Reminders are sent when due, also during quiet hours: a medicine reminder must not wait.

## Webhooks

Each hook has its own Bearer token, rotated on the Connections tab and shown once.

| Path under `/hooks/health/` | Answers |
| --- | --- |
| `reshuffle`, `meal-autogen` | 202 at once; the work runs in the background |
| `cycle-refresh`, `pebble-trainer` | when done |
| `pebble-briefing/chat/completions` | one OpenAI-style chat completion, when done (minutes) |
| `lifehub/chat`, `lifehub/doctor` | a Hale reply, within 240 s (up to 90 s per try on the main model, 30 s on the fallback, 210 s for the turn); `"page": "shopping"` says it was written on the shopping list page, where Hale (with `BIFLOK_LIFEHUB_URL` set) can also untick, remove and clear items anyone added |
| `lifehub/analysis`, `lifehub/daily-insights` | the report or insight, within 120 s |
| `lifehub/alert` | 202; the message goes to every adult with a channel, outside their quiet hours |

`tools/connect_healthhub_hooks.sh` makes new tokens for `reshuffle` and `cycle-refresh` and puts them in
HealthHub's settings without showing them.
`tools/connect_lifehub_hooks.sh` does the same for Life Hub: the five `lifehub/` hooks and `meal-autogen`, in
`server/.env` there. Life Hub acts for the person who has `lifehub_insights` on.

`tools/connect_pebble_hooks.sh` does it for Pebble Health: the trainer and the model behind the
briefing and sleep reviews. Pebble keeps its own briefing prompts; Biflok picks the model and ignores the
`model` and `temperature` it sends.

A hook never guesses whose data to use: when more than one person qualifies it answers 409 and wants
`person` in the body. LifeHub must send the token, which its n8n calls did not, and its health MCP proxy
must point at Biflok's `/mcp` instead of the PostgreSQL Health MCP.

## Supermarket offers

Set `BIFLOK_LIFEHUB_URL` to Life Hub's address (`http://10.0.0.5`) and Hale gets `health.offers`, which reads
Life Hub's `/api/offers/search`: several foods in one call, ended offers left out, cheapest first.

Hale may also use the tools of one MCP source, `tilbud`. It needs three things:

1. A gateway key limited to the offers tools, and both tools advertising `readOnlyHint: true`.
2. A `tilbud` alias in `BIFLOK_MCP_SERVERS` (see [MCP read tools](../README.md#mcp-read-tools)) with
   `"read_tools":["tilbud_get_offers","tilbud_get_offers_from_store"]`.
3. A saved source: `PUT /admin/api/tool-sources/tilbud` with
   `{"kind":"mcp","server":"tilbud","tools":["tilbud_get_offers","tilbud_get_offers_from_store"],"roles":["adult"]}`.

Without either, Hale says it can't look offers up.

## Safeguards

- Calorie and weight-loss floors, blood-pressure escalation and crisis lines are code, not prompt text.
- A dinner is set only with a named person's agreement. Clearing the shopping list or a week's plan asks
  for confirmation and reports anything left behind.
- An amount such as "200 or 300 g" is refused before logging, so Hale asks which one.
- A reply that claims something was saved or cleared when it wasn't is retried, then corrected.

## Names and an external model

When the model endpoint is not local, `health/pii.py` replaces names, contact details and CPR numbers
with placeholders before the call and restores them in the reply and tool arguments. Known limits:

- drafting a principle and the two `pebble-` hooks do not use it, so they send text unmapped;
- a host name always counts as external, even if it resolves to the LAN;
- a name that is also an ordinary word hides that word, and restored names keep the stored spelling;
- some phone formats are missed, and a run of numbers after a word like "phone" may be hidden too.

## Tests

- `eval/health/run.py --fake` runs the chat cases with a scripted model; `--real` uses a live one.
- `server/tests/test_health_parity.py` ties each replaced n8n workflow to the test that proves it.
