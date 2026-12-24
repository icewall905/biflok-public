# Biflok for Home Assistant

Biflok adds a conversation agent that answers with a self-hosted Biflok server.
Home Assistant sends the text of a turn to Biflok, streams the reply back and
speaks it, so one Assist pipeline can use the tools, routing and memory Biflok
already has.

Requires **Home Assistant 2026.8.2 or newer** (the `homeassistant` field in
`hacs.json`) and a Biflok server whose `GET /v1/info` reports `"version": 1` and
`"streaming": true`. Home Assistant has to reach the Biflok base URL over the
network — a LAN address, a VPN or a TLS reverse proxy.

## Install

The integration is published at
<https://github.com/example/biflok-home-assistant> and is not in the HACS
default list. The repository URL and its published HACS identity keep that
name until an external rename is approved; the integration's display name is
Biflok.

Both install paths need the Biflok base URL and conversation API key. In the
Biflok admin console open the **Settings** tab and find **Connect Home
Assistant**: copy the **Biflok address**, press **Reveal** and copy the **API key**.
That key is the conversation API key — `POST /v1/converse` and the optional
bridge accept it as `Authorization: Bearer <key>`.

### HACS (recommended)

1. HACS → Integrations → ⋮ → **Custom repositories**.
2. Add `https://github.com/example/biflok-home-assistant` with category
   *Integration*.
3. Search HACS for **Biflok**, install it, and restart Home Assistant.
4. Open **Settings → Devices & services → Add integration → Biflok**, then
   enter the URL and key.

HACS picks up a new version from the repository, so the manual download is only
needed when HACS is unavailable.

### Manual

1. In the same console panel press **Download Biflok**. The browser saves
   `biflok-home-assistant-<version>.zip`, named after the `version` field of
   `custom_components/biflok/manifest.json`.
2. Extract the archive into your Home Assistant **configuration directory** — the
   folder that holds `configuration.yaml`. The archive contains
   `custom_components/biflok/` and a copy of this file, so after extracting,
   `custom_components/biflok/manifest.json` must sit in the same directory as
   `configuration.yaml`. Replace an older copy rather than merging into it.
3. Restart Home Assistant.
4. Open **Settings → Devices & services → Add integration → Biflok**. In the
   **Connect to Biflok** form, enter the **Biflok base URL** and **API key**.

In the Biflok setup form, a rejected key is reported as *Biflok rejected this API key*,
an unreachable server or one without streaming as *Could not connect to a Biflok
server that supports streaming*, and a malformed URL as *Enter a valid HTTP or HTTPS base URL*.
An older published HACS version may show the previous name in those messages.

Home Assistant adds a conversation entity to the conversation-agent picker using
the selected assistant’s name. Use a separate
test Assist pipeline (Settings → Voice assistants) before switching a satellite
to it.

## Options

Settings → Devices & services → Biflok → **Configure**. Saved options reload
the entry immediately, so the conversation entity and the bridge pick them up
without a restart.

- **Assistant** — which Biflok assistant the conversation entity answers as.
  The list comes from `GET /v1/info`; when Biflok is unreachable the dialog
  still opens and keeps the current value.
- **Prefer Home Assistant intents** (default on) — the Biflok conversation
  entity gives Home Assistant's local intents a chance to handle the request
  before calling Biflok. Assist pipeline sentence triggers can also handle a
  request before the conversation entity is reached. Disabling local intent
  preference does not disable those sentence triggers.
- **Share these Assist-exposed entity states** (default empty) — the optional
  state bridge, described below. At most 256 entities.

## Entities

Each configuration entry provides three entities, plus one location tracker
per person who shares their location (see [Location](#location)):

- `conversation.<assistant>` — the conversation agent. `_async_handle_message`
  sends `text`, `turn_id`, `conversation_id`, `language`, `agent_id`,
  `assistant_id`, `device_id`, `satellite_id`, `area_id`, `user_id` and the last
  four user/assistant exchanges as `history` to `POST /v1/converse` with
  `Accept: text/event-stream`. Entries that share states also send their
  bridge ID. Progress deltas go through the normal Assist speech stream, so
  playback can begin early with a streaming-capable TTS engine and satellite.
  Biflok's **Settings → Models & runtime → Background replies** controls
  the first progress cue. When the stream disconnects on a satellite, the
  integration can supply a short spoken failure reply. Supported soundboard
  requests play their clip on the originating satellite after Assist has
  released the speaker.
- `binary_sensor.<assistant>_backend` — backend availability, independent of
  local intents. It is on while `GET /healthz` answers `{"status": "ok"}` and is
  polled every 30 seconds. It stays available when Biflok is down and reports
  off, so an automation can tell "backend unreachable" from "entity missing".
- `sensor.<assistant>_last_turn_latency` — duration of the last turn in
  milliseconds, updated after every conversation turn and every `biflok.ask`
  call. It is `unknown` until the first turn and stays available while Biflok is
  down.

## Location

The integration (0.4.0 and later) polls `GET /v1/locations` every 60 seconds and keeps one
`device_tracker.biflok_<person>` per person it has seen, with a GPS source,
`latitude`, `longitude` and `gps_accuracy` (metres), and the attributes
`battery_level` (when the phone reports it), `altitude`, `speed` and
`recorded_at` (when the phone took the fix).

- Nothing is shared by default. Each person opts in from the Biflok app under
  **Settings → Location sharing → Share with Home Assistant**.
- Home Assistant's zones apply as for any GPS tracker: the state is `home`,
  `not_home` or the zone's name. Assign the tracker to a person under
  **Settings → People** to use it for presence.
- A person who stops sharing, and every tracker while Biflok is unreachable,
  becomes `unavailable`; the entity is kept. Remove it from the entity settings
  if the person will not share again.
- A Biflok server without location sharing answers 404; the integration then
  adds no trackers and logs nothing. There is no option to configure.

## Services

- **`biflok.ask`** — `text` (required, 1–8192 characters), and optionally
  `entry_id`, `language` and `conversation_id`. It posts a single JSON turn to
  `POST /v1/converse` (no streaming) and returns the reply as the response
  variable, with `text`, `turn_id`, `conversation_id` and `silent`. `entry_id` is
  only needed when more than one Biflok entry is configured.
- **`biflok.reload`** — administrator only. Reloads a configuration entry,
  reconnecting the conversation agent and the bridge. `entry_id` is optional
  when a single entry exists.

```yaml
action: biflok.ask
data:
  text: What is on the calendar tomorrow?
response_variable: reply
```

## State bridge (optional)

Select entities under **Share these Assist-exposed entity states** to keep a
read-only snapshot of their state on the Biflok side. The integration opens an
authenticated WebSocket to `wss://<base URL>/v1/bridge` and sends
`{"type": "snapshot", "bridge_id": "<config entry ID>", "states": {...}}` whenever
a selected entity changes, and about every 15 seconds otherwise, waiting for
`{"type": "ack"}` after each one. `bridge_id` is the configuration entry ID, so
it stays the same across restarts and reloads.

- Only entities that are exposed to Assist are sent; an entity you unexpose stops
  being shared at the next snapshot.
- Each entry carries the current `state` and its `area_id`.
- The bridge is a snapshot only: Biflok cannot call services or send commands
  through it.
- Leave the selection empty (the default) to disable the bridge entirely.
- Reconnects are retried with exponential backoff from 1 to 30 seconds.

## House events (optional)

Entities under **Send every change of these entities to Biflok** feed Biflok's house rules and routines
(0.5.0 and later). This list is separate from the bridge above: an entity is sent because you picked it
here, whether or not it is exposed to Assist, and Biflok keeps the history for the number of days saved there.

- Each change carries the old and new state, the time, the area, and whether a person, an automation or
  the device itself caused it. Attribute changes are not sent.
- Nothing is kept or sent while house events are off in Biflok; the integration looks again every five minutes.
- Up to 500 changes wait while Biflok is away. After that the oldest are dropped, and Biflok is told how many.
- Send only: Biflok cannot call services through this connection.

## Troubleshooting

| Symptom | Cause |
| --- | --- |
| *Biflok rejected this API key* | The key differs from `BIFLOK_API_KEY` on the server, or the URL points at another service. |
| *Could not connect to a Biflok server that supports streaming* | The URL is unreachable from Home Assistant, the server has no database or `/v1/info` reports no streaming support. |
| *Enter a valid HTTP or HTTPS base URL* | The URL is not `http://` or `https://`, or it carries a query string, a fragment or user credentials. |
| Turn ends with an error | The reply timed out after 25 seconds, or the stream ended before its `done` event. Biflok turns that end in an `error` event are reported as *The Biflok model could not finish the reply*. |

A redirect from `http` to `https` is not followed; enter the address the server
actually serves.

## Migrating from the bridge (`retinue` domain)

The accepted bridge release keeps the installed `retinue` domain, entity IDs, services
`retinue.ask`/`retinue.reload`, options, pipelines, satellites and room/owner mappings. Move an
existing installation to this Biflok candidate explicitly with the reviewed executable migration
entry point. It runs against the real Home Assistant configuration directory with Home Assistant
stopped; it is not just a dictionary helper.

1. Stop Home Assistant and keep a protected copy of `.storage/core.config_entries`,
   `.storage/core.entity_registry`, `.storage/core.device_registry`, `.storage/core.area_registry` and
   `.storage/assist_pipeline.pipelines` (the migration command also writes its own protected backup).
2. Install the new archive `biflok-home-assistant-<version>.zip` or extract
   `custom_components/biflok/` beside the existing integration. Do not delete the bridge copy or the
   stored wake words, assistant names, room/owner bindings or pipeline assignments.
3. From the Home Assistant configuration directory, dry-run the operator entry point:

   ```bash
   python3 custom_components/biflok/migration.py --config-dir /config
   ```

4. Apply it, always with a backup directory outside the storage tree:

   ```bash
   python3 custom_components/biflok/migration.py --config-dir /config --apply \
       --backup-dir /config/biflok-migration-backup
   ```

   The command changes the config-entry domain and entity-registry platform to `biflok`, converts a
   saved default `assistant_id: retinue` option to `biflok`, and rewrites exact
   `retinue.ask`/`retinue.reload` service-call tokens in top-level YAML. It preserves `entry_id`,
   `title`, `unique_id`, `entity_id`, `data`, every other option including user wake words/names,
   area/device/owner/satellite bindings, pipeline IDs and the conversation-entity reference. A
   pipeline anchored to a preserved entity ID (for example `conversation.house_assistant`) keeps
   resolving; it is not pointed at a different engine. Custom prompts and household content are not
   edited.
5. Start Home Assistant through normal integration loading and verify the Biflok config entry loads,
   the conversation entity, backend binary sensor and latency sensor exist, one `biflok.ask` call
   works, and an Assist pipeline anchored to the preserved conversation entity resolves. Existing
   satellites, room/owner mappings and wake words remain in place.
6. Existing Home Assistant clients do not follow HTTP redirects. If the entry was configured with the
   legacy host, explicitly change the base URL in the integration to `https://biflok.example`; the
   migration preserves the configured URL because it is installation data. The legacy host is
   configured only as a compatibility redirect in `deploy/traefik/biflok.yml`.

Rollback: stop Home Assistant and restore the exact backup with the same executable entry point:

```bash
python3 custom_components/biflok/migration.py --config-dir /config --rollback \
    --backup-dir /config/biflok-migration-backup
```

Then remove `custom_components/biflok`, restore the bridge `custom_components/retinue` copy (or
reinstall the previous bridge archive), restart and verify entries/entities/pipelines/satellites. The
Biflok download route remains `/admin/api/integration.zip`; the archive is
`biflok-home-assistant-<version>.zip` with `custom_components/biflok/` inside.

The disposable real-Home-Assistant rehearsal and its bridge/cutover archive digests are produced by
`tools/rehearse_ha_upgrade.py`; see the SW-R03 deployment packet for the exact HA release and commands.

## Repository layout

This repository is the public home of the integration. Its source of truth is
the `ha-integration/` directory of the Biflok monorepo; changes are copied here
so HACS has `custom_components/` at the repository root. Keep the two in step:
the Biflok console serves the same files as a zip.

## Development checks

From `ha-integration/`:

```bash
python3 -m compileall -q custom_components/biflok
python3 - <<'PY'
import json, pathlib
root = pathlib.Path("custom_components/biflok")
for path in root.rglob("*.json"):
    json.loads(path.read_text(encoding="utf-8"))
assert json.loads((root / "strings.json").read_text()) == \
    json.loads((root / "translations/en.json").read_text())
PY
```

`.github/workflows/validate.yml` runs `hassfest` and the HACS action, and applies
to the split repository, where `custom_components/` is at the root.

### Assist Speaker ID

When the Assist pipeline uses **Speech to text with speaker**, Biflok reads
Assist Speaker ID's result for that utterance and forwards a recognized display
name to the agent. The Biflok turn log shows the recognition status and, for
a recognized speaker, their name and mapped Home Assistant person. Typed
requests and plain speech-to-text work without this optional integration.
Probable matches never become a person's identity.

For private facts and personal reminders, link the enrolled voice to a Home
Assistant person with a user account, and map that authenticated account to
the existing Biflok person scope. The Assist request's authenticated account
must agree with the recognition result. Reminders also require Biflok's
existing scheduling permissions. Biflok does not replace the Assist account
with an account inferred from the voice.

Enroll and manage those voices in the Biflok console under **People › Voice
ID**. It starts and stops a recording through the `speaker_id` services, so the
satellite still speaks the guide that walks the person through it, and it lists
each voice with its sample count and the Biflok person it maps to, so you can
check the mapping there instead of on the Home Assistant device.

### Animal sounds

Ask a Biflok Assist satellite “What sounds does a dog make?”, “What does a
giraffe sound like?” or “Play a dragon sound.” Biflok picks a bundled recording
and the integration plays it on the satellite that heard the request. This
works for household voices without a speaker profile and requires an Assist
satellite that supports the Home Assistant Announce action. The recordings
and their credits ship with Biflok under `/assets/animal-sounds/`.
