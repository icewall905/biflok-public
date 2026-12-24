# The house: events, rules and routines

Biflok can keep a short history of what happens in the house, start automations from it, and point out
routines it sees. Everything is **off** until an administrator switches it on under
**Home Assistant › House**, and a rule or routine never controls a device.

## Setting it up

1. Switch on **Take house events** on the House page.
2. In Home Assistant, open the Biflok integration's options (0.5.0 or later) and pick entities under
   **Send every change of these entities to Biflok**. This list is separate from Assist exposure. Within
   five minutes the House page shows when Home Assistant was last heard.
3. Make an automation with the trigger **When something happens in the house**. *New automation* has
   starting points for a door left open, things left on and a machine that is done.
4. Use **Test on 7 days** to see when the rule would have fired, then **Switch on**.

## Rules

An `ha_state` trigger names one entity and a state (`to`) or a number (`above`, `below`), and optionally:

| Field | Meaning |
|---|---|
| `from_state` | Only when it comes from this state |
| `for_seconds` | It must stay that way this long |
| `between`, `timezone` | Only between these times; the window may cross midnight |
| `conditions` | Up to five other entities that must have a given state |
| `cooldown_seconds` | Pause between two firings, 30 minutes by default |
| `message` | Say exactly this, with `{name}`, `{state}` and `{minutes}`. No model runs |

- **Recording first.** A new rule only writes down what it would have done. Switching it on approves that
  exact trigger: change the trigger and it records again. Editing the title or instruction does not matter.
- Without `message` the bee carries out the instruction with **read-only tools**, whoever owns it.
- Matching is code, not a model. `unavailable` and `unknown` never count as a change unless the rule names them.
- An armed rule waits for its window: a door opened at 21:55 and still open at 22:00 counts at 22:00. It also
  waits out the cooldown, so a door that is opened again and left open is reported when the cooldown ends.
- Editing a trigger, other than its message, forgets a wait that was going on. The next change starts a new one.
- A rule is used only when its owner is an administrator. Conditions use the
  entities Home Assistant sends, so pick those too.
- The Home Assistant blocklist stops control, not reading: a rule may watch a blocked entity, such as the front
  door lock. House rules never control anything.
- Changes older than five minutes when they are read start nothing. Waiting survives a restart.
- All house rules of one person share a daily limit (5), and two messages about the same entity within ten
  minutes become one. Three "Not helpful" answers in a row switch a rule back to recording.
- **Pause all** in the Hive also stops house rules; they keep recording.

Safety alarms such as smoke belong in Home Assistant. They must not depend on Biflok or a daily limit.

## Routines

Every night at 04:00 Biflok counts two shapes in the last four weeks: something that happens around the same
time on most weekdays or weekends (at least 8 days, 60% of them, within 45 minutes), and something that follows
something else within five minutes (at least 8 times, 70% of them, three times more often than chance). Changes
made by automations, entities a live rule already watches, `person` and `device_tracker` entities, and days with lost
events are left out. No model is used, and nothing acts on what is found. The answers *That's right*, *Not now* (asked again after
30 days) and *Never* show whether the finder is good enough to build on.

## What is kept

Old and new state, time, area, and whether a person, an automation or the device caused it. Not *which* person.
History is deleted after the saved number of days (60; 7 to 180), also while house events are off. **Erase**
removes everything, or one entity with its messages and routines, at once and for good. Only administrators can see
any of it.

## For developers

- Code: `server/biflok/house/` (`events` intake, `triggers` matching, `messages` outcome, `patterns` routines, `worker`
  loop in the jobs process, `api` routes under `/admin/api/house`); migration `0082_house_events`, `0083_house_armed_trigger`.
- `GET /v1/bridge/events` says `{"wanted": bool}`; the WebSocket of the same path takes
  `{"type": "events", "bridge_id", "session", "seq", "dropped", "events", "states"}` and answers
  `{"type": "ack", "seq"}` once the batch is stored. A batch sent twice is stored once. `states` is the current state
  after a connection and never fires a rule.
- The first 10 minutes after a crash, a run that was handed to a bee and never started is offered again.
- Update the server before the integration. An older server answers 404 and the integration stays quiet.
- `GET /v1/bridge/events` answers 503 while the database is away. The integration drops what it holds only when it is
  told `{"wanted": false}`.
