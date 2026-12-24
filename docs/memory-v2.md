# Memory v2 and house control

Biflok keeps one conversation per person across voice, Matrix and the console. It recalls the past when a turn points back at it, and it knows what the house is playing. Any voice at a satellite can run the music, the lights and announcements.

## Switches

| Setting | Where | Default | Effect |
|---|---|---|---|
| `memory_v2.enabled` | settings row `memory_v2` (admin API) | off | Turns on all of the memory features below. When off, prompts and tools are exactly as before. |
| `memory_v2.session_gap_min` | `memory_v2` | 30 | A pause longer than this many minutes ends a session. |
| `memory_v2.personal_history_turns` | `memory_v2` | 12 | How many turns of the current session go into the history. |
| `memory_v2.satellite_thread_turns`, `satellite_window_min` | `memory_v2` | 6, 10 | The satellite's own thread, whoever spoke. |
| `memory_v2.sticky_seconds` | `memory_v2` | 180 | An unrecognized voice on the same satellite inherits the last recognized speaker's thread as `probable`. |
| `memory_v2.recall_budget_chars`, `recall_max_items`, `recall_min_score` | `memory_v2` | 1600, 6, 0.35 | The size of the `<recalled>` block and the score an item needs to get into it. |
| `household_control` | settings row `conversation` | on | A voice at a satellite may run music, lights and announcements without being recognized. |
| `now_playing_context` | music settings | on | Every prompt ends with a `<now_playing>` block. |

## Tables

- **`conversation_turns`** (0027, 0029): one row per exchange, plus one row per message Biflok sent on its own (`kind='outbound'`).
  - Columns include `thread_key` (`p:<person>:<assistant>`, `s:<satellite>`, `m:<room>` or `c:<conversation>`), channel, satellite, area, an embedding, the search text, `recallable`, `episode_id`, and `recalled` (what the turn's prompt recalled).
  - Rows are kept for good. Erase removes them; export includes them.
- **`episodes`** (0028): the worker summarizes each closed personal session into a title, a summary, keywords, importance and an embedding.
- **`open_loops`** (0028): follow-ups an episode left open. Each is raised once in `<presence>`, then closed when the person answers or after 24 h.

## Prompt layout

The system prompt stays the same from turn to turn, which keeps it cacheable. With memory v2 on, it also carries `MEMORY_V2_GUIDANCE`. Everything that changes per turn goes at the end of the user message, in this order:

```
<text> <speaker> <person> <turn_context> <now_playing> <presence> <recalled>
```

- **`<now_playing>`** comes from a cache that the API process refreshes every 5 s (`now_playing.py`).
- **`<presence>`** shows when you last spoke, the length of this session, what Biflok sent you in the last 12 h, and one due open loop (`presence.py`).
- **Messages Biflok sent on its own** come back in the history with the local time they went out, e.g. `(you sent this Sat 09:44, background)`. The apology for a voice turn that could not finish in the background (`outbound_kind='background_failure'`, migration 0077) is still delivered, but it is never read back as history, in `<presence>` or by recall.
- **`<turn_context>`** gets a computed date line when the turn or its last few messages name a holiday (the Danish table: juleaften, juledag, 2. juledag, nytårsaften, nytårsdag, fastelavn, the Easter and Whitsun days, Sankt Hans) or an explicit date: its weekday and how many days away it is (`date_hints.py`).
- **`<recalled>`** holds saved memories, episodes and older turns, each with its date and channel (`recall.py`). A turn that does not point back at the past (`recall_cues.py`) only gets strong semantic matches.

## Tools

- **`conversation.search` and `conversation.recent`** are offered only to verified or recognized people, and only search the speaker's own thread.
- **`memory.remember`** takes `scope: household` from an adult for a fact about the home, the family or how things are done here (a correction such as "in Denmark Christmas is on the 24th"). It is saved as a normal-sensitivity household memory: active at once when the speaker's console account is an administrator, otherwise pending until someone approves it in the console (Memory). A child is never offered the scope. `profile.update` is only for facts about the speaker themselves.
- **"Forget X"** now also stops Biflok recalling the speaker's turns and episodes that mention X.
- **Correcting an answer** ("no, that was…", "det er forkert") lowers the confidence of the memories and the importance of the episodes that answer recalled.
- **House control:**
  - Tools marked `house_control` skip the identity check: `music.*`, `light_control` and `messaging.broadcast`.
  - An unrecognized voice acts as `household:<satellite_id>`, and its announcements are introduced as "Someone in the kitchen".
  - Personal tools still need a person: memory, calendar, reminders, mail and messages to a phone.
- **Playback with no room named** goes to whatever is playing, preferring this room's speaker. Short commands ("skip", "next song", "pause", "spring over") take the fast path when something is playing.

## Turning it on

1. Back up the database, then deploy. The migrations run to `0029_turn_recalled`.
2. `PUT` the `memory_v2` settings with `{"enabled": true}` through the admin settings API.
3. Episodes need `BIFLOK_CURATOR_URL` and `BIFLOK_CURATOR_MODEL` on the worker. Without them, turns are still logged and recalled, but nothing is summarized.
