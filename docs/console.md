# The Biflok console

The console is the web app at `/` (React, hash routes, `web/src`). It opens on the **Hive**. The
top of its sidebar is always unfolded: **Overview** first, then **Chat, Board, Research, Teams,
Hive**. Below them sit **Bees** (one entry per switched-on bee, then All bees and New agent),
**Pets** (their garden, apart from the working bees), **Automations** (Automations, Changes, My assistant), **Today & activity** (Today, Activity),
People, Memory, Tools & integrations, Jobs / Standing tasks, Monitoring and Settings.

## Bee pages

Each working bee has its own page at `#/bees/<id>`; a pet's address there opens its page under
`#/hive/pets/<id>` instead. Most bees have three tabs:

- **Home**: the bee's panels beside a chat with it. The chat runs a live turn with the bee's own
  prompt and tool grants under your permissions (`POST /admin/api/hive/bees/<id>/chat`, the same
  event stream as Chat); a tool that needs a spoken confirmation is refused there and is confirmed in
  Chat instead. The Home Assistant bee's chat is the household Chat (`/me/chat`). Panels call the
  bee's tools directly (`POST …/call`) through the same executor and policy as a chat turn: Home and
  Home Assistant show the house as Biflok reads it; Planner shows the agenda, reminders and parcels;
  Monitor its watches; Homelab what is broken, waiting and changed (Syndex); Archivist the memories to
  keep or discard; Worker takes a job and lists what it finished; Postmaster shows how much mail it kept
  quiet and what got through; Kitchen shows what expires, what can be cooked, the meal
  plan, the shopping list (add items) and saved recipes; bees you made show panels from their read tools.
  A service that isn't connected shows one "Connect" card that leads to Connected accounts.
- **Tools**: every tool the bee may use for you, each as a small form. Writes ask before they run.
- **Setup**: the definition (edit, switch on or off, runs, revision history), where its services
  are connected, and the automations it runs.

Two kinds of bee use the full width and keep their chat on a **Talk** tab:

- **Media**: *Discover* (a featured title, what is playing, shelves from Jellyfin and Jellyseerr, search),
  *Library* (filter, sort, mark as watched, favourite) and *Requests* (progress; approve, decline, retry and
  remove where your Jellyseerr account allows it). A title opens with its details, seasons, cast and
  trailers. A trailer loads from `youtube-nocookie.com` only when you press play, the one outside frame the
  console's content policy allows. Posters come through Biflok. Nothing here deletes library files.
- **Herald** and **Byte** (`worldnews`, `technews`): *News* is a front page from the sources you follow, with
  Like and Dislike on every story. Votes are your own; they reorder *For you* and are given to the bee when you
  chat with it, but don't change its automations. *Sources* are shared by the household: give a feed, a site
  (its feed is looked up) or a topic (searched through SearXNG), switch one off, or remove it. Stories you
  voted on are kept. The worker reads the sources in the background while the bee is on
  (`server/biflok/hive/news.py`); a new install follows nothing until you pick.

A bee's tools are its effective grants (pack plus extras) that are bound for you. A page may also
offer a few *page actions*, writes you make yourself by clicking (requesting a title on the Media
page, adding to the PantryNanny shopping list on the Kitchen page); they are listed in
`server/biflok/hive/bee_console.py` and never reach the bee's own runs.

Every assistant is a bee. The one the household talks to by voice and chat is the
**Home Assistant bee**; its personas, shared instructions and routing pages hang off its bee page
(old `#/assistants…` links redirect there).

Press <kbd>Ctrl</kbd>/<kbd>⌘</kbd>+<kbd>K</kbd> to jump to any page by name.

## Words

| Word | Means |
|---|---|
| Person | A household member Biflok knows |
| Assistant | A persona: a name and its instructions |
| Shared instructions | The system prompt every assistant starts from |
| Memory / Suggestion | A fact Biflok learned / one waiting for approval |
| Your instructions | Things you told it: style, likes, always, never, about you |
| Reminder / Watch / Package | A message at a time / a repeating check / a tracked delivery |
| Delivery queue | The administrator's view of every scheduled message |
| Notification channel | Where a person is reached: phone, speaker, Matrix, ntfy |
| Connected account | A personal service login: mail, calendar, a media server or the Syndex hub |
| Sign-in | A console login |
| Turn | One request and its reply |
| Satellite | A voice device in a room |
| Noise gate | The checks that decide whether speech was meant for the assistant ([noise-gate.md](noise-gate.md)) |
| Overheard | Speech the noise gate decided was not for the assistant |

## Where things live

| Feature | Where |
|---|---|
| How everything is doing, and what is ahead today | Home (the page the console opens on) |
| Chat with your assistant | Chat |
| Talk hands-free: speak, and hear the reply | Chat; Home › Talk |
| Have replies read aloud, or use the mic | Chat › Speak replies, Chat › mic button |
| Approve or reject suggestions | My assistant › What it knows (Today shows a count and a link) |
| Today's, this week's and this month's agenda | Today |
| Reminders: add, pause, resume, send now | Planner › Reminders |
| Default delivery and notification channels, with a test | Connections › Notifications; People › person › Notifications |
| Watches, run now, run history | Planner › Watches |
| What happened in the house, house rules and routines (administrator) | Home Assistant › House |
| Packages, archive and tracking timeline | Planner › Packages → History |
| Start private public-source research, cancel a queued job or reopen a result | Planner › Research |
| Preview sounds, replace an MP3 or restore the original (administrator) | Media › Animal sounds |
| Pick an assistant | My assistant › Assistant |
| Preferences | My assistant; People › person › Preferences |
| Your instructions | My assistant › What it knows; People › person › Instructions |
| Edit or forget your own memories | My assistant › What it knows |
| Your activity and reminders | My assistant › Activity |
| Connected accounts and their test | Connections › Connected accounts |
| People: add, import, export, erase, invite | People |
| Identities, unmapped voices, linking a heard voice | People › person › Identities & devices; People › Unrecognized voices |
| Permissions | People › person › Permissions |
| Memory inbox, household memories | Memory › Review, Memory › Household |
| Raw memory audit | Memory › Audit |
| Assistant personas and preview | Hive › Bees › Home Assistant › Personas |
| Shared instructions and their revisions | Hive › Bees › Home Assistant › Shared instructions |
| Routing draft, compare, revisions, gate word lists, name fixes | Hive › Bees › Home Assistant › Routing |
| Test conversation, Speak as, waterfall and standing-task turns | Conversation lab |
| Simulate a room for the noise gate | Conversation lab › Simulate a room |
| Turns: retained history, source filter, follow-ups, export | Monitoring › Turns |
| Why a voice turn stayed quiet; "Was this for Mycroft?" labels | Monitoring › Turns (column, filters and the turn page) |
| Delivery queue: reschedule, cancel, bulk cancel, CSV | Monitoring › Delivery queue |
| Latency, fallback and noise-gate counters | Monitoring › Performance |
| Bridges, evaluation | Monitoring › Bridges, Monitoring › Evaluation |
| Release, schema, degraded notification channels, routing model speed | Monitoring › Status |
| Models, conversation, tools, memory, voice & noise, Home Assistant, device control, music, speakers, Matrix | Settings |
| First progress message, voice handoff and standing-task limits | Settings › Models & runtime |
| Speech: speech-to-text and text-to-speech backends, the voice, and a test | Settings › Speech |
| Sign-ins, API tokens, change history | Settings › Sign-ins, API tokens, Change history |
| Theme, sign out | Sidebar footer |

A Basic sign-in sees **Me** and can preview **Media**. A Full sign-in can manage
sounds and open **Household** and **System**. Home shows personal cards to Basic users
and adds service, household and traffic cards for Full users.

## Screenshots

These screenshots were captured from the Biflok console using fixture accounts, requests
and results.

### Research in Planner

Start a public-source question, then reopen the private saved result. A listed **Search
result** is a link found during search. The other sources shown in the answer were opened
during the research run.

![Planner showing the research form and saved questions](screenshots/planner-research.png)

![A completed research result with opened sources and a labelled search result](screenshots/research-result.png)

### Reminders in Planner

Review upcoming reminders, edit a repeating reminder, or enter a new one using a phrase or a date and time.

![Planner showing upcoming reminders, delivery destinations and the new reminder form](screenshots/planner-reminders.png)

### Personal notifications

**Connections → Notifications** shows the delivery order, quiet hours for each channel and the option to try all speakers if nobody confirms on the original speaker.

![Personal notifications with Matrix delivery, quiet hours and all-speaker fallback](screenshots/notification-channels.png)

### Household speaker settings

In **Settings → Speakers & household alerts**, administrators can require confirmation on the original speaker and exclude rooms from all-speaker notifications.

![Household alert settings with spoken confirmation enabled and the kids' room and nursery excluded](screenshots/household-alerts.png)

### Connected accounts

**Connections → Connected accounts** shows enabled services and when each connection was last tested. The example includes PantryNanny, a CalDAV calendar and an IMAP mailbox.

![Connected accounts with PantryNanny, a calendar and a mailbox](screenshots/connected-accounts.png)

### Runtime settings

**Settings → Models & runtime → Background replies** controls the first progress message,
voice handoff and total response time. **Standing task limits** controls each scheduled
watch independently. This example shows a seven-second progress-message delay.

![Models and runtime settings showing a seven-second delay and standing-task limits](screenshots/runtime-settings.png)

### Turn details

From **Monitoring → Turns**, administrators can open a turn to inspect the request, response and timings.

![Turn details showing an example request and response with model timing](screenshots/turn-details.png)

### Soundboard

**Media → Animal sounds** lets signed-in users search and preview recordings. Administrators
can replace a clip or restore its bundled original.

![Animal sounds filtered to bear clips, with browser playback and replacement controls](screenshots/animal-sounds.png)

### Package history on a phone

Select **History** on a package in Planner to open its tracking timeline.

![Mobile Planner showing a package tracking timeline](screenshots/parcel-history-mobile.png)
