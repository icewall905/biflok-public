# Biflok and Home Assistant

The [Assist integration](../ha-integration/README.md) passes the authenticated caller, speaker and device context. Biflok uses the caller's exposed state snapshot for entity discovery and restricts history queries to those entities. History is adult-only.

The optional `BIFLOK_HA_CALENDAR_ENTITY` environment setting names a shared `calendar.*` entity for read-only agenda fallback. Personal CalDAV takes precedence. Leave the setting empty unless the calendar is intended to be shared with Biflok users. Calendar writes go to the person's own CalDAV account.

A saved speaker channel can announce through an Assist satellite or use the configured TTS entity with a media player. When the channel has a presence entity, playback requires its state to be `home`. The worker records the delivery destination, and the API reads that record for acknowledgements. Voice confirmation for calendar deletion must come from the same identified caller and device or conversation within 45 seconds.

Use the Office for live development tests by default. See AGENTS.md for the applicable Home Assistant rollout boundaries.


## Voice delivery and sounds

A voice-origin Biflok timer or reminder keeps the originating Assist satellite.
Enable **Ask for confirmation on the original speaker** under **Settings →
Speakers & household alerts** to ask for a reply when it is due. Configure the
person's notification routes and optional all-speaker fallback in **Connections →
Notifications**. The household alert settings accept excluded Assist satellite
entity IDs, one per line. See [timer and notification behavior](../README.md#notifications).

**Settings → Models & runtime → Background replies** controls how long a slow
turn waits before speaking its first progress update. The setting affects Biflok
progress cues and does not change the duration of a timer.

Biflok routes animal clips to the originating speaker through the integration.
Use [Media → Animal sounds](animal-sounds.md) to preview or replace the active
recording. Home Assistant sentence automations can intercept requests before
Biflok, independently of the local-intent preference.

## Light state

The assistant sets a light's brightness, colour temperature and colour, and Biflok owns the
numbers rather than the model. `biflok/lights.py` holds the house's vocabulary and turns a
request into the brightness and colour Home Assistant is asked for, so the same words mean
the same thing whether the turn came through the fast path or the model.

| Ask | Level | Brightness | Colour |
| --- | --- | --- | --- |
| max, full, brightest | `max` | 100 | unchanged |
| bright | `bright` | 80 | unchanged |
| normal | `normal` | 60 | unchanged |
| dim, dimmed | `dim` | 30 | unchanged |
| cosy, cozy | `cosy` | 20 | 2202 K |
| relax | `relax` | 25 | 2400 K |
| read | `read` | 100 | 3600 K |
| focus, concentrate | `focus` | 100 | 4200 K |
| energise | `energise` | 100 | 5500 K |
| night, nightlight | `night` | 1 | 2000 K |
| min, minimum, lowest | `min` | 1 | unchanged |

Brightness and colour are separate axes: a request about how bright changes only brightness,
so "turn it down" leaves the colour where the room had it. Only a mood carries both, because
"cosy" is as much a colour as a level.

Nothing goes below **one percent**. Every night setting the house already had sits there:
"Bathroom Nightlight" and "Food zone Nightlight" set brightness 3 of 255, and the bathroom
remote steps down to 3 before it wraps around. So "minimum" is the dimmest the house accepts,
never nothing and never off.

A relative request scales what the lamp has: "turn it down" multiplies by 0.75, "a bit" by
0.85, "much" by 0.4, and "too bright" by 0.6. Colour temperature steps 500 K at a time and
stops at the bulb's own `min_color_temp_kelvin` and `max_color_temp_kelvin`; "warmest" and
"coolest" mean those ends of its range.

The tool reads `supported_color_modes` before it writes, so a brightness-only bulb keeps its
level and drops the colour instead of failing. It refuses an axis the request never named: a
model may choose the light, but only the words the person said decide what moves. Every write
is held to the saved Home Assistant control policy, and the state is read back past the fade
before the change is reported as applied.

`BIFLOK_TOOL_LIGHT_TARGETS` narrows which lights the tool may address. An empty value offers
every light the assistant can see and the saved policy allows; a non-empty value is an extra
allowlist on top of that.

## Ducking the room while the satellite listens

A satellite that shares a room with a television transcribes the television. Turning the
room down for the half-second the assistant is listening removes most of those words before
they ever reach Biflok, which is cheaper and more certain than any rule that reads the
transcript afterwards.

The automation below lives in Home Assistant, not in Biflok: it listens for an
`assist_satellite` becoming `listening`, snapshots the media players in that satellite's
area, and ducks them. The second automation restores the snapshot when the satellite goes
back to `idle`, which is after the reply, so the answer is heard over the quiet room.

Save this as `packages/biflok_duck_media.yaml` and enable packages in `configuration.yaml`:

```yaml
# configuration.yaml
homeassistant:
  packages: !include_dir_named packages
```

```yaml
# packages/biflok_duck_media.yaml
# Silence of the room is a scene snapshot per area, taken when the wake word fires.
automation:
  - id: biflok_duck_media_for_the_microphone
    alias: Duck the room the satellite is listening in
    mode: single
    max_exceeded: silent
    triggers:
      - trigger: state
        entity_id:
          - assist_satellite.living_room
          - assist_satellite.kitchen
        to: "listening"
    variables:
      room: "{{ area_id(trigger.entity_id) }}"
      players: >-
        {{ area_entities(trigger.entity_id) | select('match', 'media_player\\.') | list }}
      level: 0.25
    conditions:
      - condition: template
        value_template: "{{ players | count > 0 }}"
    actions:
      - action: scene.create
        data:
          scene_id: "biflok_ducked_{{ room }}"
          snapshot_entities: "{{ players }}"
      - repeat:
          for_each: "{{ players }}"
          sequence:
            - action: media_player.volume_set
              target:
                entity_id: "{{ repeat.item }}"
              continue_on_error: true
              data:
                volume_level: >-
                  {{ [state_attr(repeat.item, 'volume_level') or 0.4, level] | min }}

  - id: biflok_restore_media_after_the_reply
    alias: Give the room its level back once the satellite is idle
    mode: single
    max_exceeded: silent
    triggers:
      - trigger: state
        entity_id:
          - assist_satellite.living_room
          - assist_satellite.kitchen
        to: "idle"
    variables:
      room: "{{ area_id(trigger.entity_id) }}"
    conditions:
      - condition: template
        value_template: >-
          {{ states['scene.biflok_ducked_' ~ room] is defined
             and states['scene.biflok_ducked_' ~ room] not in ['unknown', 'unavailable'] }}
    actions:
      - action: scene.turn_on
        target:
          entity_id: "scene.biflok_ducked_{{ room }}"
```

Notes before this is applied:

- The satellite list is the household's own. Every satellite that listens in a room with a
  speaker or a television belongs in both automations, or the room stays quiet.
- `area_id()` needs the satellite entity and the media player to be in the same area in Home
  Assistant. A media player with no area is not ducked.
- The level is a ceiling, not a setting: `volume_level` is never raised, only capped at
  `level` (25 percent). Restoring the scene puts back the level the room had, and a player
  that was paused before the snapshot is restored paused.
- The snapshot scene is reused per area, so two satellites listening in the same area at once
  only keep the first snapshot. `mode: single` gives that up deliberately rather than
  fighting over the volume.
- A second satellite waking while another is still answering snapshots an already ducked
  room. The ceiling form is what keeps that harmless: ducking twice leaves the room at the
  same level, and the first snapshot still holds the level the room really had.

## Listening less eagerly while the television plays

A Voice PE hears its wake word in a television, and every false wake costs a turn that has
to be gated afterwards. Lowering the microphone's own wake-word sensitivity for as long as
the television is playing removes those wakes at the source. It is deliberately paired with
the ducking above: a quieter room is what makes the less sensitive setting safe.

Two automations and one helper. The helper holds the option that was set before the
television started, so the microphone goes back to whatever the household chose rather than
to a level this file guessed.

```yaml
# packages/biflok_wake_word_sensitivity.yaml
input_text:
  biflok_wake_word_sensitivity:
    name: The wake word sensitivity to put back
    max: 32

automation:
  - id: biflok_listen_less_eagerly_over_the_television
    alias: Listen less eagerly while the living room television plays
    mode: single
    max_exceeded: silent
    triggers:
      - trigger: state
        entity_id: media_player.living_room_tv
        to: "playing"
        for: "00:00:10"
    variables:
      sensitivity: select.living_room_voice_pe_wake_word_sensitivity
      quieter: Slightly sensitive
    conditions:
      - condition: template
        value_template: >-
          {{ states(sensitivity) not in ['unknown', 'unavailable', quieter] }}
    actions:
      - action: input_text.set_value
        target:
          entity_id: input_text.biflok_wake_word_sensitivity
        data:
          value: "{{ states(sensitivity) }}"
      - action: select.select_option
        target:
          entity_id: "{{ sensitivity }}"
        data:
          option: "{{ quieter }}"

  - id: biflok_listen_as_before_once_the_television_stops
    alias: Listen as before once the living room television stops
    mode: single
    max_exceeded: silent
    triggers:
      - trigger: state
        entity_id: media_player.living_room_tv
        from: "playing"
    variables:
      sensitivity: select.living_room_voice_pe_wake_word_sensitivity
    conditions:
      - condition: template
        value_template: >-
          {{ states('input_text.biflok_wake_word_sensitivity') not in ['', 'unknown', 'unavailable'] }}
    actions:
      - action: select.select_option
        target:
          entity_id: "{{ sensitivity }}"
        data:
          option: "{{ states('input_text.biflok_wake_word_sensitivity') }}"
      - action: input_text.set_value
        target:
          entity_id: input_text.biflok_wake_word_sensitivity
        data:
          value: ""
```

Notes before this is applied:

- Both entity ids are the household's own. Replace `select.living_room_voice_pe_wake_word_sensitivity`
  with the satellite `select.*_wake_word_sensitivity` entity and confirm its option labels in
  Developer Tools → States; `Slightly sensitive` is the quietest level a Voice PE offers, and a
  device that offers fewer levels needs whichever lower one it has.
- The ten seconds of `for:` are there because channel surfing is a burst of state changes, and
  a microphone retuned on every one of them flaps audibly.
- A television that is paused, stopped or off is not playing, so the second automation restores
  the setting on any of those. Should Home Assistant restart with the helper still filled, the
  microphone keeps the quieter setting until the television next stops; running the second
  automation once by hand puts it back.
- Which rooms need this is a measurement, not a guess: the agent overview counts the silent
  turns that arrived while media was playing, per satellite per hour, so a room that never
  loses a turn to its television needs nothing here.

## A soft chirp when the assistant heard and stayed quiet

A wake word with nothing usable behind it is silenced by the gate: no model call, no
answer, no sound. The room is then left wondering whether it was heard at all. With
`gate_earcon` on in the console's voice settings, that turn comes back with the name of a
sound instead of total silence.

Biflok does not play audio itself. It names a media file, and the Home Assistant side
plays it on the satellite that heard the wake word, at the volume the room already has:

```json
{"turn_id": "…", "conversation_id": null, "text": "", "silent": true,
 "earcon": "sound/biflok/heard.mp3"}
```

The same field is in the `done` event of a streamed turn. Notes for the integration:

- The file is the household's own. Nothing ships with Biflok. A short, soft chime (a
  fifth of a second or less) is heard as "I heard you, and I have nothing to say"; anything
  much longer sounds like an answer starting, and the room talks over it.
- Play it as an announcement, not as media: it must not become the room's now-playing
  track, and it must not be ducked by the satellite's own listening.
- The field is set only for a turn that was *addressed* — the wake word or the assistant's
  name was heard — and only when the gate silenced it. A line of dialogue from a film that
  merely sounded like a request stays silent, and no settings are read for it.
- The turn is still silent everywhere else: nothing is answered, nothing is remembered, and
  no follow-up window opens.

## A whisper for a child after bedtime

With `quiet_hours` set in the console's voice settings, a child Biflok recognises at a
satellite inside that window is answered in one short, calm sentence. The reply also
carries how loud it should be spoken, as a share of the room's current level:

```json
{"turn_id": "…", "conversation_id": null, "text": "Sleep well.", "silent": false,
 "volume": 0.7}
```

The same field is in the `done` event of a streamed turn. Notes for the integration:

- Multiply the satellite's current `volume_level` by the value before the reply is spoken,
  and put the old level back once the satellite returns to idle.
- The field is absent for every other turn, including silent ones; an absent field means
  "leave the volume alone".
- The quiet hours are read on the household's own clock (the person's timezone, else the
  server's). A window like 19:30–07:00 wraps past midnight.

## Follow-ups without the wake word

A satellite named in the `followup_satellites` setting listens again after every answer, not
only after a question. Home Assistant would leave the microphone open for 15 seconds and has
no setting for it, so the satellite's own firmware closes the window: 5 seconds after an
answer, 8 after a question. Do not add a satellite whose firmware lacks that timer.

The Office, Kitchen, Bathroom, bedroom, kids' room and both living room speakers have it. Their
sources are in Home Assistant's `/config/esphome`: `respeaker-xvf3800-assistant.yaml` for the
Office, and `voice-pe-bargein.yaml` with one small file per speaker for the Voice PEs. A speaker
needs both halves: with stock firmware the wake word cannot cut into a reply, and without its
entity id in `followup_satellites` it never listens on. The saved list replaces the default.

The microphone stays shut after a goodbye or a thank-you, after a request for music or the
television, while the room's player is playing, and after a turn the router only guessed at.

What is heard in the window (`server/biflok/followup_window.py`) needs no wake word, so the
classifier is also asked whether it was said to the assistant or to somebody in the room. No
verdict means no answer. Such a turn carries the diagnostic `followup.window`.
