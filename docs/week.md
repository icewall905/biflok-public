# Week Desk: the household's week

Planner's **Week** page shows the adults' week together: who does which duty, when each adult is busy, dinners and
parcels. Biflok points out what does not fit and asks; people decide. Everything is **off** until an administrator
switches it on and each adult joins.

## Setting it up

1. **Planner › Week › Week Desk** (administrator): switch on **Use Week Desk**. Leave *Allow calendar events and
   reminders* off until the weekly message has proved useful.
2. Each adult switches on **Join the household's week** under *What you share*, and picks what each calendar shows.
3. An administrator adds the **duties**: what, days, time, who can do it and who usually does.
4. **Next weekly message › Show it** shows how the message would read now. Nothing is sent.

## What the others see

| Your choice for a calendar | Another adult sees |
|---|---|
| Only when I'm busy (the default) | the time and "busy" |
| Show titles | the title, unless the event is marked private or confidential |
| Leave out | nothing, and it does not count as busy |

- An event that takes no time (`TRANSP:TRANSPARENT`) is never shown to others. All-day events never make anyone busy.
- An event in several calendars is shown once. One private copy hides its title.
- Place and notes are never used. Parcels are shown to others only if their owner chose that.
- A speaker, or a chat other people read, only gets what every adult may see.
- From HealthHub only the dinner's name, date and whether it was chosen are used.

## Duties

| State | Meaning |
|---|---|
| assigned | the usual person is free, or somebody took it |
| proposed | the usual person is busy and another adult is free; nobody has said yes |
| conflict | somebody took it and has since become busy |
| uncovered | nobody who can do it is free |
| unconfirmed, unknown | a calendar could not be read or somebody has not joined; never treated as free |
| skipped | everybody asked said it is not needed that day |

A calendar event with the same name as the duty does not make its owner busy.

## Dinners

A dinner is **chosen** when a person set or accepted it in HealthHub, or else planned it in PantryNanny. Hale only
**suggests**: a suggestion is always shown as not decided, and Week Desk never accepts, declines or picks one.

## Messages

- **Weekly**, Sunday 17:00 by default: at most three questions, then dinners and the busiest day. A model adds a sentence
  or two when it answers. An empty week sends nothing.
- **Changes**: every 15 minutes the next seven days are compared with the last look. A message is sent only when a duty
  stops working out or nobody is home for a chosen dinner; at most three a day for each person. A calendar that does not
  answer is not a change.

Answer on the Week page, or reply to Biflok on Matrix in your private chat with the code in the message:

| Reply | For |
|---|---|
| `W12 yes`, `W12 no` | one person was asked |
| `W12 me`, `W12 skip` | everybody who can do it was asked; it is skipped only when all of them say so |
| `W12 both`, `W12 calendar`, `W12 reminder`, `W12 no` | add the duty you just took |

A question names the exact situation. If a calendar has changed since, the answer is not used and Biflok asks again.
Questions close when the duty starts, and are repeated once at most. Voice can read the week but not answer.

## Calendar events and reminders

Offered only when both the household switch and the person's own switch are on, only to the person who took the duty,
and only for that person's own calendar and reminders. Each one can be undone on the Week page. An event you changed
yourself is left alone. If a calendar does not confirm a write, Biflok checks it again and never writes it twice.

## For developers

- Code: `server/biflok/week/` (`settings`, `duties`, `build`, `words`, `questions`, `actions`, `worker` loop in the jobs
  process, `api` under `/admin/api/week`), the tool `week.get` in `server/biflok/tools/week.py`; migration `0084_week_desk`.
- `Week.seen_by(viewer)` is the only way out of `build`. The page, the messages and the model all get that hidden view.
- Kept: assignments and closed questions 90 days, writes 180 days, change states 14 days. No event text is stored.
- The Planner bee needs the grant `week.get` to read the week in its own chat; normal chat and voice have it.
- Tests: `tests/test_week.py`, and `tests/test_week_db.py` with `BIFLOK_FRESH_INSTALL_URL`.
