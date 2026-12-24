# The noise gate

A satellite hears the whole room: the television, music, and people talking to each other. The noise gate decides
whether a voice turn was meant for the assistant. A turn it rejects ends **silent**: no reply, no tools, no hold line,
no hand-off, no later announcement, and the microphone does not reopen.

Typed turns (console, Matrix, the API, a phone without a satellite) are never gated.

The code lives in `server/biflok/routing/gate.py` (deterministic rules and `GateSignals`), `routing/engine.py`
(classifier verdicts), `routing/ambient.py` (what is playing in the room) and `conversation.py` (mute mode, the route
timeout). Every decision lands in the turn's diagnostics: `route.signals`, `route.gate`, `route.conversation` and
`route.mute`. See them with `biflok-logs turn <id>`, or in the console under **Monitoring › Turns**.

## Signals

`GateSignals` is computed once per turn and passed to the rules, the classifier and the diagnostics.

| Signal | True when |
|---|---|
| `addressed` | A wake word or the assistant's name in the first five words, a trailing "…, Mycroft", the same words repeated within `repeat_seconds`, or a complaint ("are you there", "hello?") |
| `request` | A command verb from the catalog, a question aimed at the assistant ("can you", "what's the", "how do I"), or a question word with a topic the catalog can act on. A trailing "?" alone is **not** a request: Whisper puts one on most TV lines |
| `decisive` | A capability keyword other than chit-chat (lights, weather, music, timers, …) |
| `followup` | `fresh` when the assistant asked a question moments ago at this satellite, `stale` when it asked long ago |
| `continues_reply` | The assistant replied at this satellite within `challenge_seconds` (300 s) and the words share at least two content words with that reply ("What if I want rally dirt?" after "…circuits or rally dirt.") |
| `third_person_narrative` | he/she/they narration, "there's a guy", or a name followed by a comma addressing someone else |
| `media_catchphrase` | "previously on", "coming up", "after the break", "brought to you by", … |
| `media_active` | A media player in the satellite's area (or its `ambient_areas`) is playing |
| `speaker_status` | `recognized`, `probable` or `unknown`. With media playing, `probable` counts as unknown |
| `long_utterance` | More than 30 words with no addressing, no keyword and no open question |
| `background` | Overheard speech is likelier than a request: narration, a catch-phrase, a subtitle or lyrics match. Never with `continues_reply` |

A household satellite where nobody is recognised keeps its own follow-up memory (reply age, last words, repeats), the
same as a recognised voice does.

## Decision table

Rules run top to bottom; the first one that matches decides. "Unaddressed" means voice, not `addressed`.

| # | Condition | Outcome (reason) |
|---|---|---|
| 1 | The room is in mute mode ("Mycroft, movie time") and the turn has no wake word plus keyword | silent `muted` |
| 2 | Only punctuation or filler ("uh", "hmm") | silent `noise` |
| 3 | A not-for-me phrase: "never mind", "not you", "ignore that" | silent `not_for_me`; a turn still working at that satellite is cancelled |
| 4 | Unaddressed short exclamation or profanity with no request, no keyword, no fresh follow-up | silent `reaction` |
| 5 | Unaddressed, transcript language outside the household's languages | silent `not_household_language` |
| 6 | Unaddressed single word that is not a keyword, not a standalone word ("stop", "pause"), not a device name, and no question was just asked | silent `isolated_word` |
| 7 | Unaddressed, no keyword, two or more sentences with dialogue markers | silent `dialogue` |
| 8 | Unaddressed, ends mid-clause ("…and the", "…it's") | silent `fragment` |
| 9 | The assistant's question is stale and this is the answer | silent `stale_followup` |
| 10 | A reopened window after a question, and the words don't answer it (yes/no, a number, a room, a name) | silent `offtopic_followup` |
| 11 | A deterministic command (lights, media transport, timers) | answered on tier0, no model |
| 12 | Classifier says ignore, or confidently says chat, and the words carry no evidence (addressed, request, keyword, fresh follow-up, `continues_reply`) | silent `classifier_ignore`; under `classifier_min_confidence`, `classifier_ignore_low`. An ignore whose own reason is `request`, `greeting` or `followup` is not an ignore. A repeated line is asked again rather than answered from the verdict cache |
| 13 | As 12 but the speaker is not recognised and the verdict is unsure: the verdict stands even against evidence | silent `classifier_ignore_low` |
| 14 | Unsure chat/generalist verdict, unaddressed, nothing in the words vouches for a request | silent `low_confidence_chat` |
| 15 | Unaddressed, not `continues_reply`, and the classifier's `addressed_to_assistant` is under `addressed_threshold` (under `media_addressed_threshold` while media plays and there is no keyword) | silent `unaddressed` / `media_unaddressed` |
| 16 | Confident classifier verdict for an expert | answered by that expert (`structured_router`) |
| 17 | Over 30 words, unaddressed, no keyword | silent `overlong_utterance` |
| 18 | Classifier unavailable or timed out, unaddressed, no plausible request (`continues_reply` counts as one) | silent `classifier_unavailable` |
| 19 | Classifier unavailable or timed out on a device command verb ("Please turn it off then.") | answered by the home expert (`house_command`) |
| 20 | Classifier unavailable or timed out, `continues_reply`, no keyword | answered by the expert that gave the reply (`reply_topic`) |
| 21 | The whole routing step takes longer than 2.5 s on an unaddressed voice turn without `continues_reply` | silent `route_timeout` |
| 22 | Anything else | answered on tier1 (`keyword`, `semantic` or `fallback`) |

A device command the house lookup already read from the words (it tried the light and could not place it) skips the
router and goes to the home expert (`device_command`). Like `house_command`, it is not a guess, so the held-back rules
below do not apply to it.

The classifier waits at most 0.4 s for a model slot and then has its own 1.9 s for the verdict. With
`speculative_prefill` on, the start every voice question shares is read again every 45 seconds, only while no turn is
live and a slot is free (`prompt_cache.py`). Typed turns are never treated as overheard: an `overheard_*` ignore on a typed turn is dropped.

The transcript matching the subtitles of what is playing (`subtitle_match`) or the current song (lyrics) makes the turn
`background`, so the classifier must decide it (rules 12–15).

After routing, a turn that got through without addressing and that the router only guessed at is still held back:

- On its first model round it has no tools.
- It gets no web search and no background hand-off.
- It makes no later announcement for an unrecognised speaker.
- Its reply is capped at 20 words.
- The specialist may answer `[IGNORE]`, which also ends the turn silently.

## Tuning

Change one thing at a time, then watch **Monitoring › Performance › Noise gate** and the labelled turns.

| Symptom | Look at | Change |
|---|---|---|
| TV lines get answered | Monitoring › Turns, filter *Answered*, column *Noise gate*; label them **Overheard** | Raise `addressed_threshold` or `media_addressed_threshold` (Settings › Voice & noise). Set `ambient_areas` so a satellite knows which TV it hears. Add the show's catch-phrases under Home Assistant bee › Routing. Use "Mycroft, movie time" for a film night |
| Real requests are ignored | Filter *Silent*, label them **Was for Mycroft**; ask "Mycroft, what did you hear?" right after | Lower the threshold that fired (see the turn's *Decision*). Add the missing command verb or keyword in Home Assistant bee › Routing. Add a mis-heard name under name fixes |
| One-word answers are dropped | Reason `isolated_word` | Add the word to the standalone list in Home Assistant bee › Routing |
| Too many `classifier_unavailable` or `route_timeout` | Monitoring › Status › Routing model (p95 over 1.5 s is shown as a warning) | Give routing its own small model with `BIFLOK_ROUTING_URL` / `BIFLOK_ROUTING_MODEL` |
| Unsure verdicts flip either way | Reason `classifier_ignore_low` / `low_confidence_chat` | Move `classifier_min_confidence` (0.3–0.9, default 0.55) |
| False wakes per room | Performance › *False wakes a day* | Lower that Voice PE's wake-word sensitivity while the TV plays (docs/home-assistant.md) |

Try a change before saving it: **Conversation lab › Simulate a room** runs one test turn as if a satellite heard it,
with the TV or music playing, and the waterfall shows the gate's verdict.

## Measuring

- `eval/routing_cases.json` holds every logged chatter line as a silent case, plus real requests as controls.
- `uv run python ../tools/replay_routing.py --noise-report` prints false replies, missed replies and silence latency
  by reason.
- Labels from **Was this for Mycroft?** and from "Mycroft, that wasn't for you" are written to the `turn_labels` table.
  The nightly job appends them to `eval/local/`.
