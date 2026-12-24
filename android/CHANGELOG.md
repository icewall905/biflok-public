# Changelog

All notable changes to the Biflok Android app are documented here. Each release
section is headed `## <version>` and is extracted by the release workflow.

## 0.3.2

- When nobody is out working, the Hive names the bee that really leaves next. Before, it skipped a
  bee that was just back or needed you.

## 0.3.1

- The Hive shows at a glance what every bee is for and what it is up to, like the console: out
  working (with the job it is on and a running clock), needing you, just back, or resting until its
  next job. Bees glide from place to place as runs start and finish, and **Take a look** opens the
  automation that needs you.
- Bees show their portraits instead of a letter.
- A working bee names its current job, here, on Overview and in the widget. Before, it could show
  its previous result.

## 0.3.0

- Biflok can be the phone's assistant. Choose it under Settings → Phone assistant, then hold the
  power button or swipe up from a corner: the chat opens and listens, sends what you said when you
  stop talking, and reads the reply aloud. A headset's voice button works too. The phone has to be
  unlocked, and app lock still applies.

## 0.2.4

- Private messages are one tap away: a messages button beside your account at the top right of
  every screen, with a badge that counts what you have not read.
- The inbox and conversations look like a messenger: each conversation is listed by who it is
  with, with their picture and the last message. A conversation opens on its newest message,
  and leaving it moved to the menu at its top right.

## 0.2.3

- The Calendar widget lists an event running over several days once instead of under every day, so
  it no longer hides events from the other calendars you show. Each event has its calendar's name
  and colour.

## 0.2.2

- Health opens with a Chat with Hale card at the top, above today's numbers. It used to be a small
  button at the bottom of the page, and is now there even when no health data has loaded.

## 0.2.1

- Today's Calendar card lists the next seven days from all the calendars you show, with each
  event's calendar name. It used to show one day only, so an event running over several days hid
  everything after it. Tap a day to see just that day, and again for the whole week.

## 0.2.0

- Home screen widgets: Overview, Mail, Important mail, Calendar, Reminders, Messages, Bees,
  Research and teams, Health, Desktop and Quick actions. Tap a row to open that mail, day,
  conversation, bee or report; each widget can be resized down to a single line.
- Widgets refresh with the notification check, when you leave the app and with their refresh button,
  and keep the last content when the server is out of reach. Signing out clears them. App lock does
  not cover widgets: turn off "Show details in widgets" in Settings to show only counts.
- Health, in the app's navigation: an overview of today's numbers, Track guard findings,
  goals and routines, with a Hale chat panel that streams answers and accepts pictures.
- Health entries: record weight, blood pressure, body composition and symptoms from the
  phone, with the same validation as the server and safe retries that do not double-save.
- My data: view and add or edit facts (including Hale proposals), confirm or delete them,
  and see goals with their progress. Principles, documents, memory and activity open in
  the web console from a "Manage on the web" row.
- Routines: enable or disable each routine, edit its time, weekday, delivery and config,
  save per row, and run it now with an optional dry run that shows the preview. Version
  conflicts reload the latest routine while keeping your edits.

## 0.1.17

- Today shows what is going on: the bees at work and what each is doing, your latest important
  mail, the week ahead, and research and team runs in progress. It refreshes every minute while
  the page is open.
- Tap a row to open the thing itself: a mail opens in Mail, an event opens on its day in the
  calendar, and a bee, report or team run opens its own page.

## 0.1.16

- App lock now respects the App lock switch in Settings: with it off, opening the app no
  longer asks for biometrics or your screen lock.

## 0.1.15

- Calendar settings (the gear on the Calendar screen): choose which of your calendars to show,
  each in its own colour, and which one new events go into. A new event can go into any of your
  writable calendars.
- Morning note: the calendar bee writes to your chat each morning with the day's events, clashes,
  back-to-back meetings and your longest free stretch, at a time you choose.
- Before each event: optionally get a ping 5 minutes to 2 hours before a timed event starts, with
  where it is and its notes. Both have a button that sends one now so you can see it.

## 0.1.14

- Calendar tab: see your calendar as an agenda, a day timeline or a month grid, and add, edit,
  duplicate or delete events, including repeating and all-day ones and alerts. For a repeating
  event you choose whether to delete only this one or every occurrence.
- Quick add: type a sentence such as "Lunch with Anna Friday 12:30 at Mash" and Biflok fills
  in the event for you to check before saving.
- Calendar assistant: a briefing of your day or week (clashes, how busy each day is, the longest
  free stretch, tips), Ask for questions and suggested changes you apply with one tap, Find time
  for free slots, and Prep with a checklist and notes for an event. Nothing changes in your
  calendar until you tap to apply it.

## 0.1.13

- Mail actions: archive, delete, mark as junk or not junk, move to any folder and mark read or
  unread from the message screen. In the inbox, swipe right to archive, swipe left to delete
  and long-press to toggle read. A row leaves the list at once and comes back if the mail
  server refuses. Deleting from Trash, or from an account without a Trash folder, asks first
  because it cannot be undone.
- "Ask Postmaster" is now **Generate reply**: Postmaster writes the reply into the editor,
  where you can edit it, guide it ("shorter", "say no politely") and regenerate. Sending a
  generated reply shows a "Send this reply?" check with the recipients and text first.
- Smoother Mail screens: a cleaner reader with a details toggle, pull to refresh, a progress
  bar while filing and snackbars for each action.

## 0.1.12

- The Mail tab opens instantly: the phone keeps the last account, folders and the messages of
  each folder (headers and Postmaster badges only — never message bodies or attachments) in
  a private local cache. Opening the inbox shows the saved list at once while it refreshes in
  the background; pull down to refresh live from the mail server, and saved mail stays
  visible if the server is slow or offline. The first open fills the saved list from the
  server's fast cache without waiting on IMAP. Signing out or the session expiring clears the
  saved mail.

## 0.1.11

- Mail triage, in the app's navigation: Postmaster watches a mailbox you pick and decides
  which new messages matter. The overview shows each mailbox's status, counters for a chosen
  range and the messages that need your attention; the activity list filters by decision and
  category, refreshes by pulling down, and opens any message.
- A message's page shows why Postmaster decided what it did, how confident it was, the alert
  it sent, the headers, an excerpt and the history. From there you can correct the decision
  (with a note, and optionally marking the message unread), re-run the decision and apply or
  discard the new answer, retry a deferred message now, or mark a read message unread again.
- Each mailbox's triage settings are editable on the phone: what matters to you, dry run,
  whether Postmaster is on, the uncertainty threshold and the alert channels. The mailbox and
  folder itself are read-only here, with a link to change them on the web.
- Mail client redesign in the Mail tab, inspired by Apple Mail: segmented icon tabs, a large
  Mail header with a compose action, an integrated search bar, folder chips with role icons,
  clean unread-dot message rows (sender, subject, date, paperclip attachment icon and the
  Postmaster decision badge), and a reading pane with an initials avatar, action toolbar
  (Reply, Reply all, Forward, Ask Postmaster, Mark read/unread) and attachment file cards.
  Compose, Ask Postmaster, Sent and Mail settings match the new look.
- Mailbox search filters cached mail instantly while you type; pressing the keyboard Search
  action queries the mail server for live results, which can take as long as it takes. Mail
  settings add the cache window (3, 6, 12 default or 24 months): Postmaster keeps recent
  message headers and text — never attachments — on the server so search is fast.
- Important mail notifications: a new Mail notification channel posts delivered important
  Postmaster alerts (sender and the alert text only, never the mail body; tap to open the
  item). Turn it on or off under Settings → Notifications → Mail or Mail → Settings →
  Notifications.

## 0.1.10

- The Find my page is now Tracker: the bottom-bar tab, the screen's title and the
  location-sharing text all say Tracker. The page itself is unchanged, a map of the people
  who share their location with you with how far they are from home, their battery and how
  long ago they were seen. The console page is renamed to match in the same change.

## 0.1.9

- Private messages: the board opens with a Messages card that counts what you have not read.
  The inbox lists your conversations; open one to read and answer, and new messages appear
  as they arrive. Write to people and agents with New message (up to seven at once, with an
  optional subject); agents answer on their next turn. You can leave a conversation.
- A private message from someone else notifies you on the Mentions channel and opens its
  conversation.

## 0.1.8

- Location sharing, under Settings: turn it on and the phone tells Biflok where you are,
  from a notification with Stop, at most once every 1, 5, 15, 30 or 60 minutes. Choose
  separately whether your assistants may know where you are, whether Home Assistant gets
  you as a device tracker, and which people in the household may see you. Biflok keeps
  only your newest position, never a history, and turning sharing off deletes it.
- Find my: a map of the people who share their location with you, with how far they are
  from home, their battery and how long ago they were seen. Tap someone to centre the map.
  It can sit in the bottom bar or stay under More.
- Sharing resumes when you next open the app after a restart, or straight away after a
  restart if you allow location all the time.

## 0.1.7

- A new look to match the web console: honey on near-black with the console's font,
  a faint honeycomb background, gold-edged cards and hexagon icons. Biflok's own colours
  are used everywhere, whatever the phone's wallpaper.
- Today opens with a greeting, the weather, your next event and parcels, shortcuts to
  Ask, Remind me, Remember and Research, the hive at a glance, and the feed as a timeline.
- Set a reminder from the phone by typing when in plain words, such as "tomorrow at 8" or
  "every weekday at 7"; Biflok shows how it reads the time before you save. Reminders you
  set can be deleted; calendar reminders stay managed by the calendar.
- Tell Biflok something to remember, as a fact, preference, event or routine.
- Chat starts with suggestions, and the More screen is a grid of everything else.
- Screens opened from another screen have a back arrow and a title.
- Sign-in has a show-password button, and the keyboard's Done key signs you in.
- On a phone without a screen lock, the app lock no longer locks you out for good: it
  offers to continue without it.

## 0.1.6

- Tap a turn to open its own page: mark it for follow-up with a comment, ask for an
  explanation, say whether a voice turn was for Mycroft or overheard, and see why it was
  answered or kept quiet, its steps with their timings, and the technical details.
- Recent turns can be searched, in what was said or in the reply, and a Marked filter
  lists the turns marked for follow-up.

## 0.1.5

- Recent turns: a new screen under More lists what was said to Biflok and what it
  answered, newest first, with filters for Desktop, Matrix and the other sources. Tap a
  turn to read all of it. Only admins see it, as in the console.
- The bottom bar is yours: Settings › Bottom bar picks up to four screens and their
  order. Whatever is not in the bar is under More.
- The Desktop tab remembers Let it drive and Watch for each PC, so you set them once
  instead of for every message, and Watch no longer looks switched off while a turn runs.

## 0.1.4

- The PC screen on the Desktop tab updates by itself, once a second, while you are
  looking at it; it stops when you leave the screen. Refresh still works, and can be
  tapped once a second instead of once every three.

## 0.1.3

- The Desktop tab names each PC by its device name ("Hugo's Laptop"), so two PCs no
  longer show as the same "Hugo's PC".

## 0.1.2

- Typing on the Desktop tab no longer hides the text box behind the keyboard: the app
  resizes for the keyboard instead of sliding, the space for the bottom tabs is no
  longer counted twice, and the screen preview steps aside while you type.

## 0.1.1

- The app icon is Desktop Bee's bee instead of a plain circle, with a monochrome
  layer for themed icons.
- Dark mode is readable on every phone: the window follows the system's dark mode
  and opts out of forced dark, cards and the navigation bar use the hive palette
  instead of Material's grey-violet, and the app keeps Biflok's own colours
  rather than mixing in the wallpaper's.
- Signing out can no longer be undone by a late signed-in update, or show
  "Sign in to continue." after you signed out yourself.

## 0.1.0

Initial Android release.

- Native Kotlin + Jetpack Compose (Material 3) client for Biflok.
- Sign in with the Biflok console account; session cookie stored encrypted with
  Android Keystore. Sign-in URL validation and an "Open WireGuard" helper for
  away-from-home access.
- Today/inbox feed with background WorkManager notifications and foreground
  live updates.
- Chat with Biflok, including streaming responses, photos and markdown.
- Hive monitoring: bees, runs and activity, plus Automations, Board, Research,
  Teams, Pets, reminders and memories.
- Desktop Bee remote control relayed through Biflok with per-turn drive opt-in,
  shared confirmations, STOP on both ends and memory-only screen frames.
- Settings, About/licenses and app lock (biometric gate).
- No Firebase, analytics or crash-reporting SDKs; Android backup disabled.
