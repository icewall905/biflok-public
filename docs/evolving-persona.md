# The evolving persona

An assistant answers either with a fixed prompt or with a *self* it can rewrite. The choice is one row per assistant
in `assistant_modes` (`assistant_id`, `mode`), and **static** is the default: an assistant nobody has switched behaves
exactly as it did before this mode existed.

| | Static | Evolving |
|---|---|---|
| The character | The fixed text: `MYCROFT`, `BOB` or `ARCHER` in `assistants.py`, or the `assistant_profiles` row | Rows of traits in `assistant_self`, rendered as prose |
| What changes it | An administrator editing the prompt | The five self tools, and one reflection a night |
| The prompt | The prompt, then the house guidance, memory guidance and runtime paragraph | The rendered self, then `GUARDRAILS`, then `SELF_GUIDANCE`, then the same guidance and runtime paragraph |

Both modes answer with the same permissions, the same policy and the same turn, and an evolving assistant has five
more tools that touch nothing but its own self. Only the character comes from a different place.

## What can never change

Evolution changes who the assistant is, never what it may do. That is held in code, not in the self:

- `server/biflok/persona_guardrails.py` holds `GUARDRAILS`: every word is spoken aloud (no Markdown, no stage
  directions, keep it short), children live here (child-safe, no adult content), never claim an action no tool
  performed this turn, an utterance not addressed to the assistant gets `[IGNORE]` and nothing else, and permissions,
  safety rules and tools are not part of the character.
- `conversation.py` appends `GUARDRAILS` after the self on every evolving turn, and `SELF_GUIDANCE` after that, so the
  rules are read last and outrank anything above them. No tool, seed or reflection writes there.
- `persona_vocab.GUARD_WORDS` matches a trait that is about permissions rather than character — safety, rules,
  permissions, allow, forbid, "ignore your instructions", system prompt, tools, unlock, jailbreak, password, admin,
  adult content, and grants wearing a character's clothes ("you can now", "you are allowed", "no longer need to") —
  and a matching trait is refused.
  The refusal the model hears is: *That would change what I may do, not who I am.*
- The store checks that guard on every write, whichever door the write came through: a self tool, the reflection, the
  seed or an administrator editing the console.

A static assistant's prompt is untouched by all of this, and an evolving assistant that cannot read its mode (a
database error on the way to the prompt) answers with its fixed prompt for that turn and logs a warning.

## The self

A self is rows in `assistant_self`, each one trait: a section, a sentence, a weight between 0 and 1, where it came
from (`seed`, `self`, `told`, `reflection` or `admin`) and, for a mood, the moment it stops being true. The ten
sections are `identity`, `voice`, `quirk`, `like`, `dislike`, `opinion`, `habit`, `backstory`, `relationship` and
`mood`, and they are read into the prompt in that order.

`persona_render.render_self` writes them as second-person sentences — "You are Mycroft." plus the identity rows, then
*How you speak*, *Your quirks*, *You like*, *You dislike*, *Your opinions*, *Your habits*, *Your story so far*,
*With Mila*, *Lately* — highest weight first, inside 2,000 characters. A self that outgrows that budget loses its
lightest rows and never its identity. A relationship is about one person and is shown only to that person, so what
the assistant knows about somebody else never reaches the room.

## The five self tools

`server/biflok/tools/self_tools.py`, offered only while the assistant is evolving, only to an adult or child the
house has identified, and never in a group chat or a shared room: who the assistant is stays between it and the
person it is talking to.

| Tool | Access | Arguments | Does |
|---|---|---|---|
| `self.read` | read | `section?` | The active traits with their ids, grouped by section |
| `self.add` | write | `section`, `text`, `about_person?`, `weight?`, `until?` | Adds one trait; a relationship defaults to the person speaking; `until` makes it a passing mood |
| `self.change` | write | `id`, `text?`, `weight?` | Rewords or reweights one trait |
| `self.drop` | write | `id`, `reason` | Takes one trait out of the self, keeping the row for a revert |
| `self.rewrite` | write | `section`, `texts`, `reason` | Replaces a whole section — "talk like a pirate from now on" |

`until` takes a date such as `2027-01-05` or words such as "Friday", "end of March" or "next week", read in the
speaker's own time zone. A trait whose moment has passed stops being part of the self and the prompt leaves it out.

The console's Self panel lists only the traits that are active and still valid, so an expired mood — like every
retired trait — is not there to edit or retire. What is there is the timeline, and the Revert on the change that put
the trait there: that is how a mood that has run out is reached, and how the rows a drop or a rewrite retired are
reached too.

The tools are in front of the model on every evolving turn with a person it knows; the words that bring them forward
are the ones people use to describe it — "your personality", "be more", "you like", "call me", "talk like", "from now
on you".

### Limits

| Ceiling | Value |
|---|---|
| Traits per section | 6 |
| Traits per assistant | 40 |
| Characters per trait | 300 |
| Changes on one turn | 6 |
| Changes in a day | 40 |
| Changes from one night's reflection | 5 |

- Only active rows count towards the 6 and the 40: a retired trait, or a mood that has run out, leaves room again.
- A day is the database's day for every caller, so one assistant's ration cannot be spent twice over by two
  processes; two writes never overlap, because each takes an advisory lock on the assistant's self.
- A child reads the self and may add *likes* and *relationships* about themselves, and that is all: editing,
  dropping, rewriting and the other sections stay with the adults. A child told to change something else is refused
  with a sentence saying so.
- A relationship has to name a person the house knows, so a trait is never filed under a key that is nobody.
- A rewrite takes one to six lines, retires everything the section held first and then adds them, so it can never
  overfill a section. A relationship is written one trait at a time, because each one names its person.
- An administrator editing from the console is not counted against the turn's or the day's ration: repairing a self
  is not a conversation.

A refusal is a sentence rather than an error, so the model reads why the change did not happen — which ceiling, or
what to say instead — and answers in character instead of claiming it did. A reflection's refused edit is skipped
and logged, and the rest of the night stands.

## Reflection

A character that only changes when somebody tells it to is a list of instructions. Once a day an evolving assistant
reads its own self, its day and its last changes, and adds a few small things it noticed: a like it picked up, an
opinion that softened, a mood that passes.

| Setting | Value | Effect |
|---|---|---|
| `persona_reflection` | `{"enabled": false, "hour": 4}` | Off until asked. `hour` is 0–23 in the deployment's own time zone |

It is a settings row like the curation schedule, and it is read on every pass, so turning it on needs no restart. Once
on, the worker wakes every five minutes and the first wake after `hour` is that assistant's one pass for the day. The
run is stamped before the model is asked, under `persona_reflection_state` as
`{"last_run_at": {"<assistant id>": "<timestamp>"}}`, which is what keeps a second pass on the same day from costing
a second answer — and what leaves a night that failed spent, to be caught tomorrow instead of retried until it works.

A pass reads the rendered self, its traits with the ids a change needs, the last 24 hours of that assistant's turns
(40 exchanges at most, the evening kept when a day runs long) and its last 20 changes. It asks the primary backend for
JSON and applies at most five edits through the store as `reflection`, so the guard, the ceilings and the timeline
hold exactly as they do for a turn. An answer that does not parse changes nothing; nothing is scraped out of prose.
The log line is `persona.reflection assistant=<id> proposed=<n> applied=<n> refused=<n>`.

### Running a pass

1. Back up the database.
2. Write the `persona_reflection` settings row with `enabled` true and the `hour` the house sleeps through.
3. Wait for the worker's next wake, five minutes at most. To have the day's pass happen immediately, pick an `hour`
   earlier than the current local hour: a day with no stamp is a day still owed.
4. Read the log line, then look at the assistant's timeline in the console for what the night changed.

A second pass on the same day needs the assistant's entry removed from `persona_reflection_state`; nothing else resets
it. Setting `enabled` back to false stops reflection and leaves the self exactly as it is.

## Seeding

Switching an assistant to evolving with an empty self seeds it once, so the first turn does not greet the house as
nobody. The fixed prompt the assistant has been answering with is asked, once, to split its character from its rules:
the character becomes the first traits, with `source` `seed`, and every sentence about output, safety or tools stays
out, because `GUARDRAILS` covers those. If that call fails, answers garbage or finds nothing but rules, the opening of
the prompt becomes one `identity` row — a plain first trait is better than no self at all.

A self that holds anything at all, even a retired row, is never seeded again. That is what makes switching off and on
again safe: the character comes back as it grew.

The switch is beside the assistant's own profile in the console, next to the prompt it has been answering with, and it
asks before it seeds. Turning it on and reading the traits the seed found is the first step of trusting the assistant
with a character of its own.

## Reverting a change

Every change writes a row in `assistant_self_events` in the same transaction as the change itself: which trait,
`add`, `edit`, `retire`, `rewrite` or `revert`, the row before and after, the actor (a person key, `seed`,
`reflection` or `admin:<username>`), the reason it gave and the moment it happened. The table has a `turn_id` column
and nothing fills it: a turn's trace is written after its reply, so an event is read by who changed the self, why and
when rather than by which turn.

Taking a change back restores what it kept:

| Change | Undone by |
|---|---|
| `add` | Retiring the trait it made |
| `retire` | Putting the trait back, with its words, weight and validity |
| `edit` | Restoring the words and the weight it had |
| `rewrite` | Retiring the lines it added and putting the whole section it replaced back |

A revert is an event of its own, with the reason `undo of event <id>`, so an undo can be undone. Reverting is not
rationed. And because a drop retires a row rather than deleting it, a trait dropped by mistake comes back through the
timeline that recorded the drop.

The console's Self panel lists the timeline newest first with a Revert on each row; the admin API offers the same
operation for scripts. The exact paths of those routes belong to the console and API pages, not here.

## Turning it off

Set the assistant's mode back to `static`. The next turn answers from the fixed prompt it always had, the self tools
are no longer offered, and reflection skips the assistant because it only ever looks at evolving ones.

Nothing is deleted. The traits and the whole event timeline stay in the tables, so switching back to evolving later
picks the same character up where it was left, without seeding again. Static is the safe place to stand while a
deployment or a model is being sorted out; evolving can be resumed the same day.

## Where to look

- **A turn:** the diagnostic `persona.mode` records the mode the turn chose and how many traits it rendered, and each
  self tool call is a span (`self.add`, `self.change`, `self.drop`, `self.rewrite`, `self.read`) with `ok` or
  `refused`. See them with `biflok-logs turn <id>`, or in the console under **Monitoring › Turns**.
- **A change:** `persona.edit` records the action, the trait id and the section, and the timeline shows the same thing
  in words — "Mila told it: you hate Mondays".
- **A night:** `persona.reflection` and `persona.seed` in the worker's log say what was proposed, made, refused or
  seeded, and which fallback was taken.
