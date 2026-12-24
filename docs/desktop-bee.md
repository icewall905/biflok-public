# Desktop Bee

Desktop Bee is Biflok's Linux desktop companion. It lives in the KDE system tray, shows a small
always-on-top window you can type in, answers questions about what is on your screen, and — when
you allow it for that turn — moves the mouse and types on the keyboard to finish a task. While
it watches, it writes short notes about what you are doing. Those notes stay on this machine.

The app is one Python process in `desktop/`: a Qt event loop with asyncio through `qasync`, an
xdg-desktop-portal session for the screen and the input, and one WebSocket to Biflok at
`/v1/desktop`. The Biflok side is in `server/biflok/desktop/`.

Target: KDE Plasma 6 on Wayland, Python 3.14, PySide6, GStreamer with `pipewiresrc`, and
xdg-desktop-portal-kde. Other desktops, X11 and other operating systems are out of scope for
this version. Several pieces of the app are still landing, so read
[Status of this tree](#status-of-this-tree) before you rely on one of them.

## What it does

- Sits in the system tray with five states you can read at a glance (see [the tray](#the-tray)).
- Shows one overlay window with a chat transcript, the current action, a confirmation card and a
  STOP button.
- Sends what is on screen to Biflok when you ask a question or when it decides the screen
  changed enough to be worth a background note, and shows the reply as it streams in.
- Waits for your answer before an action that sends, submits, buys, deletes or changes settings,
  and shows you what the action is, why it was asked and a zoomed crop of the target.
- Keeps one local SQLite database of sessions and notes, and sends a bounded slice of it as
  context with each request.
- Stops everything — cancels the turn, lets go of every key and button — when you press STOP,
  pick **Stop** in the tray menu, or use the stop shortcut.

## What it never does

- It never types a password, one-time code, card number, IBAN or API key. Text that looks like
  one of those is refused, and so is any typing while the focused window's title looks like a
  password, sign-in or payment form.
- It never presses `ctrl+alt+Delete`, `meta+l`, `ctrl+alt+Backspace` or `ctrl+alt+F1` … `F12`,
  and never a key that is not on its allow-list.
- It never looks at or acts on a window on the privacy blocklist (see
  [privacy](#privacy-the-blocklist-and-the-kill-switch)).
- It never acts at all while **Let it drive** is off, which is the state after every start.
- It never writes a frame to disk. Frames live in memory, in a 30-slot ring, until they are
  replaced.
- It never captures desktop sound and never records video.
- It refuses every action while the screen is locked and while the bee is paused. The lock is
  read from `org.freedesktop.ScreenSaver.ActiveChanged` on the session bus; without a
  screensaver on the bus it logs one warning and the pause is the only switch.
- It never hides KDE's own screen-sharing indicator, and it does not suppress the consent
  dialog.
- It never puts the Biflok token in a config file, a log line, a URL or a query string.

## Status of this tree

This page describes what the code does today. Several pieces of the plan were still landing
while it was written, and where that is so this page says so rather than describing the finished
feature.

| Piece | State |
| --- | --- |
| Tray, overlay, confirmation card, one session controller | In the tree and covered by tests. |
| Local note store (sessions, notes, search, retention, summary) | In the tree and covered by tests. |
| `desktop.*` tool protocol, `/v1/desktop` socket, turn loop, observer, speech routes, settings and the session table (Biflok side) | In the tree. |
| Live portal session on the real desktop (screen capture and input) | Works on KDE Plasma 6 Wayland: one portal session (consent once, then the restore token) on an fd-passing D-Bus connection (`FdJeepneyTransport`), 1 fps capture, pointer and keyboard input. Verified live on 16 December 2026. |
| Capture pipeline | Live through the portal's PipeWire descriptor (`pipewiresrc fd=… path=…`): 1 fps, 1280×720, 30-slot ring. |
| Global shortcuts | The shortcuts session starts on a normal launch; KDE shows its bind dialog once. Until it is accepted the tray menu reaches everything. |
| Notes window and settings window | `ui/notes_window.py` and `ui/settings_window.py` implement 05 §5.4 and 04 §4.5 and are covered by their own tests. They were landing in the same wave as this page; a build that predates them shows a notice in the tray instead of opening them. |
| Voice | Push-to-talk behind the overlay's **Mic** button and the `talk` shortcut. |
| Installer | `packaging/` is in the tree: `install.sh`, the `.desktop` template, the icons and a README, with a test that drives the script against a throwaway `HOME`. The install from a clean virtual environment is the one step nobody has run by hand yet. See [Install](#install). |
| `--calibrate` | Opens a real portal session, clicks five marks in its own full-screen window and reports the error (0 px at scale 1 on the 16 December run). |

Everything below that touches the desktop — the tray, the overlay, the confirmation card, the
safety gate, the note store — is reachable today with `--fake-platform`, which draws a synthetic
1280×720 screen instead of asking for a portal session.

## Requirements

- KDE Plasma 6 on Wayland. The app uses `org.freedesktop.portal.RemoteDesktop` (version 2) and
  `org.freedesktop.portal.ScreenCast` (version 5) for the screen and the input, and
  `org.freedesktop.portal.GlobalShortcuts` (version 1 or newer) for the shortcuts. Where the host
  portal registry (`org.freedesktop.host.portal.Registry`) exists, the app registers its app id
  with it; where it does not, the launcher entry names the app scope instead.
- A Biflok server you can reach over `wss://`. Biflok's Desktop bee, the `/v1/desktop` route and
  the `desktop` settings group have to be deployed on it.
- For a run from a checkout: `uv`, and a Python 3 with `gi` (PyGObject) and the GStreamer
  typelibs, because the capture pipeline imports `Gst`.

## Install

### With the installer

`desktop/packaging/install.sh` is the installer. It is safe to run again, and it writes only
these places:

| What | Where |
| --- | --- |
| The virtual environment | `desktop/.venv` (override: `BIFLOK_DESKTOP_VENV`) |
| The launcher entry | `~/.local/share/applications/org.biflok.DesktopBee.desktop` (`XDG_DATA_HOME` is honoured) |
| The icons | `~/.local/share/icons/hicolor/`, an SVG plus PNGs at 16, 22, 24, 32, 48, 64, 128 and 256 px |
| The autostart copy, only with `--autostart` | `~/.config/autostart/org.biflok.DesktopBee.desktop` (`XDG_CONFIG_HOME` is honoured) |

```bash
desktop/packaging/install.sh              # venv, editable install, launcher entry, icons
desktop/packaging/install.sh --autostart  # also start the bee when you log in
desktop/packaging/install.sh --dev        # install pytest, pytest-asyncio and ruff too
desktop/packaging/install.sh --uninstall  # remove the entry, the icons and the autostart copy
```

The script creates the environment with
`uv venv --system-site-packages --python /usr/bin/python3` (the distro's PyGObject and GStreamer
typelibs have to be visible inside it), installs the project editable, renders the `.desktop`
entry with the virtual environment's `biflok-desktop-bee`, and validates the entry with
`desktop-file-validate` when that tool is installed. Before it writes the entry it runs the
console script's `--version`, so an environment that cannot start the app fails at install time
instead of at first launch. It never reads or writes the Biflok token, `config.toml`, `notes.db`
or the portal restore token. The script's own README, with the test-run path overrides, is
[desktop/packaging/README.md](../desktop/packaging/README.md).

The launcher entry is not decoration: the portal resolves the app id through it, and the host
portal registry refuses `org.biflok.DesktopBee` with `App info not found` until the file exists
(see [Troubleshooting](#troubleshooting)).

`install.sh` landed while this page was written, and its own test runs it in a throwaway `HOME`
with a stub virtual environment. The install from a clean virtual environment on a real desktop
is still the one check nobody has done; treat the commands above as the installer's own interface
(`install.sh --help` prints them) rather than as a step this page has verified end to end.

### From a checkout

This is the path that works today, and the one [Checks](#checks) uses:

```bash
cd desktop
uv venv --system-site-packages --python /usr/bin/python3
uv pip install -e '.[dev]'
.venv/bin/python -m biflok_desktop_bee --fake-platform
```

There is also a console script, installed by `uv pip install`:

```bash
desktop/.venv/bin/biflok-desktop-bee --fake-platform
```

A start with `--fake-platform` asks for no permission and opens no portal session. Without it,
the app opens the overlay and the tray, runs the KWin helper, and has no screen and no input
until the live platform is wired.

### Your first real start

1. Install the launcher entry (above), because the portal needs it.
2. Open the app's **Settings…**, enter the Biflok URL and paste a token (see
   [the token](#the-biflok-token)); the settings window writes the file and the keyring for you.
3. Start Desktop Bee. The first start that opens a portal session shows one consent dialog:
   approve sharing the whole screen and allow remote control. KDE remembers that decision, and
   the next start reuses the saved restore token instead of asking again. `--reset-portal`
   forgets it, so the dialog appears again. In this checkout only `--calibrate` opens that
   session; see [Status of this tree](#status-of-this-tree).

## The Biflok token

Desktop Bee signs in with an ordinary Biflok API token that carries an extra flag,
`can_desktop`. The flag is additive and independent of the token's scope, but the token must
belong to a person, because the bee acts as that person. Use a `limited` token: it is
person-bound by definition, so it is the one the app can actually use. A `full` token is accepted
by the create route with the flag set, but the create route binds no person to a full token, and
a desktop session refuses a token with nobody to act as — there is a test for exactly that
(`a full token with nobody to act as` in `server/tests/test_desktop_ws.py`).

The server refuses a socket, with close code 1008, when the token is missing, revoked, without
`can_desktop`, or without a person.

Creating a token: sign in to the console as an administrator and use **Settings › API tokens**,
or call the route the console calls. `POST /admin/api/tokens` takes the body
`{"name": "desktop-bee", "scope": "limited", "can_desktop": true}` with the administrator's
console session, and returns the token secret once, in its `token` field.
`GET /admin/api/tokens` lists your tokens — every token at all, for an administrator — and each
row carries `can_desktop`. In the console, choose **Limited** access and tick **Desktop app** on
the create form; the token list marks such tokens with `· Desktop app`.

Where the token is kept: the Secret Service, through `keyring` — service `biflok-desktop-bee`,
user name `token` — so on KDE it is held by KWallet. It is never in `config.toml`, never in a
log line, and never in a URL; `config.py` refuses a `biflok_url` that carries a username, a
password, a query or a fragment.

Storing the token: the settings window's **Biflok** section has a write-only field. It is a
password field that starts empty, the value goes to the keyring, and saving clears the field
again; **Forget stored token** deletes it. A build that predates the settings window has no way
to write the token, and the app then runs without a session and says so.

The connection is TLS-only: `https://` or `wss://` for any host, a plain `http://` or `ws://`
only for `localhost`, `127.0.0.1` and `::1`. The app builds `wss://<host>/v1/desktop` from the
URL you give it and keeps any path you added (`https://host/biflok` becomes
`wss://host/biflok/v1/desktop`).

## The five shortcuts

| Id | Default trigger | What it does |
| --- | --- | --- |
| `overlay` | `Meta+Shift+B` | Show or hide the overlay |
| `ask` | `Meta+Shift+A` | Show the overlay with the cursor in the input box |
| `talk` | `Meta+Shift+Space` | Push to talk: press records, release sends |
| `watch` | `Meta+Shift+W` | Start or stop watching the screen |
| `stop` | `Meta+Shift+Escape` | **STOP**: cancel the turn and let go of every key and button |

The five ids, triggers and descriptions are in `hotkeys.py`; the tests pin them. The portal
spells the triggers in its own syntax (`LOGO+SHIFT+b`): KDE does not know a `Meta` modifier
there and drops such a trigger. Shortcut events come from the portal's own object path with the
session handle as the first argument, and the app ignores events for any other session.

The shortcuts go through the xdg-desktop-portal `GlobalShortcuts` interface, so the compositor
owns the bindings and you rebind them where KDE keeps every other shortcut: **System Settings ›
Shortcuts**, under the app's own group, with the same five entries. The app reads the bindings
back with `ListShortcuts` (and follows `ShortcutsChanged`), so a settings view can show the
triggers you actually have instead of the defaults. A shortcut the compositor has no trigger for
is reported as `unassigned`.

If the portal interface is missing, Desktop Bee logs one warning and runs in tray-menu-only
mode: every shortcut's action stays reachable from the tray menu.

**In this checkout the app does not start the shortcut session yet.** The module and its tests
are here; the wiring into `app.py` is not. Until it lands, use the tray menu.

## Modes

| Mode | Capture | Model calls | Actions |
| --- | --- | --- | --- |
| **Idle** | Off | None | None |
| **Watching** | 1 fps into the frame ring | The observer only, at most one note per `observe_interval_seconds` (20 s by default) | None |
| **Asking** | On for the turn | One turn with the newest frame and your notes | None; the bee may look |
| **Driving** | On | A step loop that gets a fresh frame after every action | Yes, each one past the safety gate |

Watching and Asking/Driving overlap: a question asked while watching uses the same frames, and
the watch flag stays on across the turn, so the icon does not flicker while the bee answers. A
turn with **Let it drive** on shows the driving bee until it ends.

**Let it drive** is off after every start, and the overlay's toggle turns it on for the session.
With it off, the request carries `allow_actions: false` and Biflok offers the bee only
`desktop.look`, `desktop.zoom` and `desktop.ask_user`; the client's own safety gate refuses acting tools as
well, so two independent layers have to agree before the mouse moves.

### How it finds what to click

- **A 0-1000 grid.** The model points on a grid over the whole picture, and Biflok turns that into
  frame pixels. Qwen's vision models are trained on this grid; asked for pixels they miss about half
  the time. A model trained on another convention will miss in the same way.
- **Words first.** Each click names its target before its point.
- **A second look.** Biflok crops the area around the point, enlarges it and asks the model to point
  again. If the target is not in the crop, Biflok looks for it in the whole window in front and
  checks what it finds on a second crop. If that fails too, the first point stands. An answer at
  the side of a crop, where labels are cut off, is looked at again from the middle.
- **The right window.** When a point falls outside the window in front, Biflok first shows the model that whole
  window and asks again. Items in menus and dialogs are left
  out, because those can hang outside the window.
- **What changed.** Each result says whether the screen changed. The same action that changed
  nothing twice is not run a third time. Small movement outside the active window, such as a clock or
  a level meter, does not count. The app sends the window's place for this (`active_window.area`), so
  update the Biflok server before the app, and roll the app back before the server.
- **Slow programs.** After a click that seems to change nothing, Biflok waits two seconds and looks
  again before it says so. A second click would close the menu the first one was about to open.
- **One-step typing.** `desktop.type` can click its field and replace what it holds first.
- **Addresses.** A path or web address typed right after Ctrl+L goes in without a click, which would
  undo the selection. Typed after a click instead, the result says how to replace the whole address.
- **Zoom.** `desktop.zoom` gives the model a close-up for reading. It runs on Biflok, not on your PC.
- **No going in circles.** After six close-ups without an action, or three window switches in a row,
  the call is refused and the model is told what to do instead. A click that brings back a screen it
  brought before is pointed out; after four of those in a row, repeats are refused and the model is
  told to report what it did not find. A program that could not be opened twice is not tried again, and after four names that open
  nothing the model is told that it is not installed.
- **Text fields.** A field ("the Name field") is looked for in the whole window in front, because its label is
  outside a close-up of a wide box and the model's first point is often beside it. A button or icon in a field
  gets the usual close-up. After F2 the new name is typed without a click, which would end the renaming.
- **Not the same round again.** Steps done twice in the same order that end on the same screen are not begun a
  third time (up to six steps a round), and the same text is not typed a fifth time. Paging through something is not affected, because the screen differs.
- **Several files.** `desktop.click` with `ctrl: true` adds a file to the selection. A plain click in a file list
  says that it let go of the other files, or that it only selected a folder and did not open it. A click whose own
  reason says that it adds a file is done with Ctrl, and one that opens a folder as a double-click once a single click
  was seen not to open it. This needs the app of the
  same version; an older one makes a plain click.
- **Copying.** After Ctrl+C the result says that a copy never shows on the screen, and to go on and paste.
- **Leaving a window.** The model sees only the newest picture. When `desktop.open` brings another program to
  the front, a separate short model call first copies out of the old window what the task may need, and the
  result carries that text. Without it the model made up the numbers it had seen.
- **Files in a browser.** `~/Documents/page.html`, or a guess such as `/home/user/...`, typed in a browser becomes
  `file://~/...`, and the app fills in the real home folder. This also needs the app of the same version.
- **Dragging.** The pointer moves in twelve small steps and rests before the drop. A single jump moved
  nothing on Wayland, where a program learns the drop place from the movements after the first.
  After "Move Here" the result says the move was carried out: a file gone from the folder looked like a
  failure to the model.
- **Repeated keys.** Return or Escape is not pressed a fourth time in a row, and a Return that opened
  another program is pointed out.
- **Answers.** A reply that only says the answer is visible on the screen is sent back once. When the
  model writes an aside beside `desktop.done`, a summary with the quote or number wins.
- **Which one is selected.** An answer that names the selected, active or current one of several options is
  checked before you get it. Biflok takes a fresh picture, and a separate short model call lists every
  option with its mark (border, fill, check mark, bold name). If none has one, the model is sent back to
  scroll and look, at most twice. One scroll of the model goes on by itself, up to eight more, until a marked
  option is in view or the list ends, and its result says what is marked. If the model answers without having
  scrolled, Biflok looks through the list itself, down and back up. Searching the page or its source for the
  word is refused. The pointer
  rests on the title bar meanwhile, because a tile under it gets a border too. If the model still
  guesses, the reply says that it cannot tell. An answer from a page that had not finished loading is
  sent back too, and one that could not be checked says so. This adds two to six seconds, and about
  three for each scroll.
  In a file manager a thin frame around a file is the keyboard focus and not a selection. Radio buttons are
  measured: the model points at each circle, and the one with a dot in its pixels counts, because a small
  model reads a dark theme's empty circle as filled. The check knows Danish questions too.
- **Program names.** `desktop.open` knows everyday words and other desktops' programs: "control panel"
  or `gnome-control-center` opens System Settings on KDE, "word" the installed word processor. An
  installed program of that name always wins.
- **Saving.** When a save dialog is in front, the result tells the model to type the whole path
  (`~/Downloads/name.txt`), because the dialog starts in whatever folder was used last.
- **Knowing when to stop.** On its last step, or after three refused calls in a row, the model can only finish: it answers
  from what the picture shows and says what it could not do.
- **Program tips.** With Dolphin in front, the result of an action carries a short order: Ctrl+3 for the
  list view, the **Close** button for a split view that hides the Modified column. Kate, KCalc, Konsole,
  LibreOffice Calc and Writer, and the browsers have one too. They are `PROGRAM_TIPS` in
  `server/biflok/desktop/tools.py`; a small model follows them there and ignores them in the prompt.
- **File lists as text.** After Ctrl+3, or a click on **Close** or a column header in Dolphin, a separate
  short model call copies out the visible rows (name, size, date). Biflok tells files from folders by
  their size, works out the newest, oldest, largest and smallest, and hands that over with the picture.
  It covers the visible rows only. Dates it cannot read, such as "5 minutes ago", are left to the model.
- **The right window.** `desktop.open` says where the opened window is on the grid. A window narrower
  than 45 % of the screen, or one that opens under the overlay, first gets the free side beside the
  overlay, so all of it is in the picture and **STOP** stays in reach; it keeps that size. A maximized
  window is left as it is. A click that brings another program to the front is answered with a warning.
- **One window.** Opening a program a second time in one task raises its window instead of starting
  another one. A program opened for the first time in a task still starts as usual.
- **Five clicks a spot.** A sixth click on the same spot in one turn is refused, even when the screen
  changed each time.
- **Dead keys.** `~`, `^` and backtick are typed as dead key plus space on layouts, such as the Danish
  one, that have no key for them (`desktop/biflok_desktop_bee/layout.py`).
- **No old answers.** The note a task leaves goes to the model without the answer, and a request asked
  again goes without its earlier rounds. Your own notes list keeps the whole text.
- **Looking only.** While **Let it drive** is off the model is told so, and says it rather than trying.

Turns run at temperature 0. A turn may take five minutes and 32 tool calls, not counting the time a
card waits for you. Changing the bee's budget in Hive replaces those limits.

Pausing (**Pause 15 min** in the tray, or a pause the observer applies itself) refuses actions
while it lasts, and a resumed pause does not turn **Let it drive** back on.

## The overlay window

Frameless, translucent, resizable, about 380×520, titled `Desktop Bee — overlay`, or
`Desktop Bee — driving` while a turn drives. Its picture never leaves the PC: the frames show a grey
box there. So that no menu or dialog stays hidden behind it, the overlay moves aside when one opens
under it during a driving turn, and goes back when the turn ends. It holds:

- a header: the bee, the title, the mode chip (`Idle`, `Watching`, `Asking`, `Driving`, plus
  `· paused` or `Error`), **New chat** and **Minimise**, with the **Watch** and **Let it drive**
  toggles on the row below;
- the transcript as chat bubbles, your lines on the right and the bee's reply on the left as it
  streams in; an empty chat shows a one-line hint;
- the current action line, written the way the plan writes it:
  `→ click (640,360): Open the downloads folder`;
- the inline confirmation card, hidden until an action needs an answer;
- the question card, which appears when the bee calls `desktop.ask_user`: the question, a text
  field, **Send** and **Cancel**, and Escape to cancel. The answer goes back to the bee as the
  tool's result; a cancelled or unanswered question says so instead of inventing an answer;
- the red **STOP** button, shown only while driving;
- the input bar: a hold-to-talk mic, the text field and a send arrow.

**Minimise** hides the window completely; nothing of Desktop Bee stays floating on the desktop.
A left click on the tray icon (or **Open** in its menu) brings it back where you left it, and a
question from the bee brings it back by itself. Watching carries on while it is hidden; the tray
icon shows the state.

While driving, the overlay tells the window manager it does not accept focus, so the window the
bee is driving keeps the keyboard. It takes focus back when you click its input box or the
confirmation card.

### The confirmation card

The card appears inside the overlay when an action needs your answer. It shows what the action
is, the reason it is being asked (for example `this types the text and then presses Return`), and
a 2× crop of the frame around the target point. **Allow** and **Deny** are the buttons; Enter
allows and Escape denies when the card has focus, which you give it by clicking the card. After
60 seconds with no answer the card denies itself and says `No answer in time — denied`.

An action is asked about when Biflok marks it `needs_confirmation`, when it is
`desktop.type_submit`, when it is a `Return` after typing in a browser, mail or chat window, or
once after fifteen steps in a turn (`It has taken 15 steps — continue?`). A declined action is
reported back to Biflok with the note `user declined`, which is what the server matches on: it
records the call so the same action is never asked twice, and tells the bee not to repeat it.
STOP closes a card that is up, and a card nobody answers gives up after 20 s (inside the
server's 30 s action window) with `the user did not answer`.

## The tray

Five icons, drawn rather than loaded from files, in the panel's own size:

| State | Icon | When |
| --- | --- | --- |
| Idle | A muted gold bee | Nothing is running |
| Watching | An open eye | Watching, or a question in flight while watching |
| Driving | A bee in motion | A turn with **Let it drive** on |
| Paused | Two bars | You paused the bee |
| Error | A red circle with an exclamation mark | The connection failed |

The tooltip is one line: `Desktop Bee — <state> · last note 14:32`, or `· no notes yet`. Error
wins over everything, then paused, then driving.

The menu, in order, and what each item does today:

| Item | Action |
| --- | --- |
| Open | Show the overlay, unless it is already up |
| Ask… | Show the overlay with the cursor in the input box |
| Start watching / Stop watching | Toggle watching; stopping closes the note session |
| Pause 15 min / Resume | Pause or resume actions and notes |
| Stop | The kill switch; enabled while a turn runs or while driving |
| Notes… | Opens the notes window; a build that predates it shows `The notes window arrives with DB-21.` |
| Settings… | Opens the settings window; a build that predates it shows `The settings window arrives with DB-21.` |
| Reconnect | Open a fresh session to Biflok |
| Quit | Close everything cleanly |

A left click or double click on the icon toggles the overlay.

## What it stores, and what Biflok keeps

### On this machine

- **`~/.local/share/biflok-desktop-bee/notes.db`** — one SQLite database, file mode 600 inside a
  mode 700 directory, WAL with `secure_delete` on so a deleted note is overwritten rather than
  left in a free page. It holds `sessions` (start, end, an editable title and the running
  summary), `notes` (`at`, text, app, activity, importance, tags, `source` = `observer`, `task`
  or `user`, pinned, edited, folded into the summary) and an FTS5 index over note text and app
  for search.
- **`~/.local/share/biflok-desktop-bee/portal-restore-token`** — the portal's restore token, mode
  600. It is what lets the second start skip the consent dialog. `--reset-portal` deletes it.
- **`~/.local/share/biflok-desktop-bee/logs/biflok-desktop-bee.log`** — a rotating log file (1 MB,
  three rotations). No frames, no typed text, no note text and no token go into it at any level;
  the console copy shows warnings and errors only.
- **`~/.config/biflok-desktop-bee/config.toml`** — the settings, and no secrets.
- **The token** — in the Secret Service (KWallet), not in a file this app writes.

Two environment variables move the config file and the data directory, which is how the tests and
the packaging check keep away from a real home directory: `BIFLOK_DESKTOP_CONFIG` names the
config *file*, and `BIFLOK_DESKTOP_DATA` names the data *directory*.

Notes are trimmed by retention: 30 days by default, purged when the store opens and once a day
after that. The store treats `0` as "keep everything", but the config loader accepts only 1 to
365, so from the config file the longest window is 365 days. Nothing in the app syncs a note to
Biflok.

### The notes window

**Notes…** in the tray opens the local notes. It is the only place notes are managed, and it has
no network code: every change goes straight to `notes.db`.

| Part | What it does |
| --- | --- |
| Sessions list | Title, date and note count; **Rename…**, **Delete…** (a confirmation that says it cannot be undone) and **Start new session** |
| Summary | The selected session's summary, editable, with **Save summary** |
| Notes list | Each note's time, app and text, with **Edit**, **Pin**/**Unpin**, **Delete**, and **Delete selected** for a multi-selection |
| Search | Full-text search across every session |
| Filter | By app and by activity |
| Pause notes | Fifteen minutes, one hour, or until resumed |
| Forget last 15 min | Deletes the notes of the last fifteen minutes in the open session, and clears the summary when it had already folded them in |
| Export… | Markdown of the selected session, to a file you choose |
| Delete everything… | Every session and note; it needs the word `delete` typed to go through |

Closing the notes window leaves Desktop Bee running in the tray, and so does closing the
settings window. Closing the overlay quits the app, which is what its close button means.

### At Biflok

- **`desktop_sessions`** — one row per WebSocket session: when it opened and closed, the client
  version and platform, four counters (turns, actions, observations, declined) and an
  `end_reason`. No frame, no note text and no chat text ever reaches it. Administrators read it
  at `GET /admin/api/desktop/sessions`; the agent API reads the same rows at
  `GET /agent/api/desktop/sessions` for the person a token is bound to.
- **A turn trace** — one row per turn in the ordinary trace log with `source="desktop"`: the tool
  names and their coordinates, how many steps ran, why the turn stopped, and each frame as the
  stub Biflok already uses for a stored picture, never the bytes. Your own words are kept only
  when the owner turns `retain_turn_text` on; until then the trace holds their length, for
  example `<27 chars>`. Notes are never stored, only counted.
- **Usage** — every desktop model call is recorded with mode `desktop`, so Performance shows
  where the tokens went.
- **Frames and notes in a request** are used for the answer and then dropped. Biflok keeps
  neither.

## Privacy: the blocklist and the kill switch

### The blocklist

A window is private when its class or its title matches the list. Window classes are matched
case-insensitively, and a trailing `*` makes the entry a prefix match:

`org.keepassxc.KeePassXC`, `1password`, `bitwarden`, `org.kde.kwalletmanager5`,
`org.kde.kwalletmanager`, `polkit-kde-authentication-agent-1`,
`org.kde.polkit-kde-authentication-agent-1`, `pinentry*`, `ksecretd`.

Title patterns are regular expressions, and the default is
`(?i)private browsing|incognito|inprivate`.

While a private window is focused, the capture pipeline stores a placeholder frame
(`Private window — hidden`) instead of the pixels, the session sends that placeholder to Biflok
rather than the real screen, the observer skips its look, and every action is refused with `the
active window is on the privacy blocklist`. The refusal appears in the overlay as
`Refused: <reason>.` The overlay's lock icon from the plan is not drawn by this build yet.

Your own entries are added to the defaults, never used to replace them: a private window that
was blocked by default stays blocked when you add more. A title pattern that is not a valid
regular expression is refused when the config is read, so a typo cannot quietly disable a
protection.

### The kill switch

Three triggers do the same thing: the overlay's **STOP** button, the tray's **Stop** item, and
the `stop` global shortcut (when the shortcut session is wired).

STOP cancels the turn on Biflok, releases every key and mouse button the bee still holds, refuses
every later action of that turn, and shows `Stopped`. Every pressed key and button is tracked as
it is pressed, so the release is complete rather than a guess. Releasing runs twice on purpose:
once when STOP arrives, and again when the turn ends, because an action in flight can press
something after the first sweep.

Moving the physical mouse during a driving turn is meant to pause it. That check is not
implemented: it needs pointer coordinates from the portal, which the calibration run could not
measure (see below).

## Settings

The settings live in `~/.config/biflok-desktop-bee/config.toml`. Every key is optional, so a
missing file is the same as the defaults. An unknown key, a wrong type or a value outside its
bounds is refused with an error naming the file, rather than silently corrected.

| Key | Default | Accepted | Read by |
| --- | --- | --- | --- |
| `biflok_url` | empty | `https://` or `wss://`, or plain `http://`/`ws://` to this machine only; no user, password, query or fragment | The client |
| `device_name` | empty (this computer's hostname) | one line, at most 64 characters | What Biflok and the phone app call this computer (Settings › Biflok › Device name); used from the next connection |
| `observe_interval_seconds` | 20 | 10–300 | The observer |
| `allow_actions` | `false` | true or false | The settings window; a session always starts with **Let it drive** off |
| `speak_replies` | `false` | true or false | The settings window and `voice.py` |
| `voice` | empty | up to 120 characters, one line | The settings window and `voice.py` |
| `send_immediately` | `true` | true or false | `voice.py` |
| `grid_hint` | `false` | true or false | The settings window; the frame grid itself is not drawn yet |
| `frame_max_width` | 1920 | 0, or 640–3840 | Capture: the widest frame sent. The height follows the screen's shape, so an ultrawide screen is not letterboxed; 0 is the screen's own width, capped at 3840×2400. Read when the app starts |
| `capture_fps` | 1.0 | 0.1–2.0 | Capture: frames a second while idle (0.1 is one every 10 s). During a request it captures at 2 fps |
| `debug_save_frames` | `false` | true or false | The settings window; nothing writes frames to disk yet |
| `retention_days` | 30 | 1–365 | The note store |
| `autostart` | `false` | true or false | The settings window, which writes the autostart entry |
| `privacy_window_classes` | the nine classes above | a list of strings | The safety gate and the observer |
| `privacy_title_patterns` | the private-browsing pattern | a list of regular expressions | The safety gate and the observer |
| `confirm_type_classes` | firefox, chromium, google-chrome, thunderbird, org.kde.kmail2, element, discord, slack, signal, telegram | a list of strings | The safety gate |

### The settings window

**Settings…** in the tray opens the window that edits this file, in seven sections:

| Section | Options |
| --- | --- |
| Biflok | The URL; the token (a write-only field, stored in the keyring, with **Forget stored token** beside it); **Test connection**, which opens one `/v1/desktop` session with what you typed and closes it again; **Choose monitor…**, which re-runs the portal's own source selection (it needs a live portal session) |
| Observing | The observe interval, 10–300 seconds, and the coordinate grid hint |
| Screen capture | **Frame size** (1280, 1920, 2560 or 3440 wide, or the full screen resolution) and **Capture rate** (0.1–2 fps). A bigger frame makes small text readable for the model at the cost of upload and model time; it applies from the next start. The rate applies at once |
| Voice | Push-to-talk behind the overlay's **Mic** button and the `talk` shortcut. |
| Privacy | The window classes, the title regular expressions, **Restore the defaults**, and the retention in days |
| System | **Start Desktop Bee when I log in** |
| Debug | **Save frames to disk (debug)**, off by default and marked with a red warning |

Saving runs the same validation as the config file, through `Config.from_table`, so a URL without
TLS, an interval out of range or a title pattern that is not a regular expression is refused with
the same sentence, before anything is written. The file is written back atomically with mode 600
and holds no secrets. The window itself does not talk to Biflok or to the portal: it asks the app
to run **Test connection** and **Choose monitor…** and shows the answer.

A build that predates this window shows a notice in the tray instead; then edit the file and
restart the app.

On Biflok, the settings group `desktop` holds what the server decides, and the console reads and
writes it at `GET`/`PUT /admin/api/settings/desktop`:

| Key | Default | Bounds | What it does |
| --- | --- | --- | --- |
| `enabled` | `true` | true or false | The server-side kill switch: off refuses every desktop session and both speech routes |
| `max_steps` | 25 | 1–60 | Steps in one turn; the turn ends `stopped: "step_cap"` at the cap |
| `observe_min_seconds` | 20 | 10–300 | The gap Biflok tells the app to keep between background notes, in the `welcome`. The app also has its own `observe_interval_seconds`, and Biflok refuses a seventh observation in a minute |
| `confirm_tools` | `["desktop.type_submit"]` | up to 64 tool names | Tools the server always marks as needing confirmation |
| `allowed_server_tools` | `[]` | up to 64 tool names | Biflok tools a desktop turn may run besides its screen tools (web search, lists, reminders...). A tool named here counts as granted to the bee |
| `allow_server_writes` | `false` | true or false | Off: only the read tools from that list. On: its write tools too. The tool policy still decides each call; a tool that asks for confirmation is refused, because a desktop turn has no confirmation step for server tools |
| `retain_turn_text` | `false` | true or false | Keep typed text in turn traces |

The console edits these in **Settings › Desktop Bee**, with a checkbox per tool.

### Notifications on your computer

A person's notification channel of type **Desktop Bee** (Person › Notifications) sends reminders
and timers to the Desktop Bee app as a desktop notification, and puts a line in the overlay. It
only counts while the app is running and connected as that person: Biflok refreshes each open
session's `seen_at` every 20 seconds, the worker uses the channel only when a session was seen in
the last 75 seconds, and otherwise the next channel in the person's order is tried. A queued
notice nobody picks up in 10 minutes is dropped. A reminder can also ask for `desktop` as its
channel. Delivery as a whole still follows the server's notification switch. Biflok stores the
queue in `desktop_notices` (`0065_desktop_notices`) and pushes it as the `notice` message on
`/v1/desktop`.

## Command line

`biflok-desktop-bee --help` lists these options:

| Flag | What it does |
| --- | --- |
| `--fake-platform` | Run against the synthetic platform instead of the xdg-desktop-portal session |
| `--calibrate` | Opens a real portal session, clicks five marks in its own full-screen window and reports the error (0 px at scale 1 on the 16 December run). |
| `--scale FACTOR` | With `--calibrate`: the pointer scale factor to map with (default 1.0) |
| `--no-clicks` | With `--calibrate`: open the session and report, but click nothing |
| `--reset-portal` | Forget the saved portal restore token, so the next start asks again |
| `--verbose` | Log at DEBUG |
| `--exit-after SECONDS` | Quit after that many seconds, for smoke tests |
| `--version` | Print the version and exit |
| `-h`, `--help` | Print the usage and exit |

Exit codes: 0 on a clean run; 1 when the platform fails to start, when the session cannot be
started, or when a calibration run did not complete or measured worse than 3 px; 2 when the
config file cannot be read.

The console script `biflok-desktop-bee` and `python -m biflok_desktop_bee` take the same
arguments.

## Troubleshooting

**The consent dialog does not appear, or the screen stays empty.**
A normal start does not open a portal session in this build: it logs `no live platform is wired
yet: run with --fake-platform (DB-23)` and runs without a screen. `--calibrate` is the one mode
that does open a session, and it needs a human to approve the dialog. If you approved it once,
KDE remembers the permission; `--reset-portal` deletes the saved restore token so the dialog
appears again. That is also how you take the permission back for this app.

**`Could not register app ID: App info not found`.**
The portal resolves `org.biflok.DesktopBee` through its installed launcher entry. Without
`~/.local/share/applications/org.biflok.DesktopBee.desktop` the host portal registry refuses the
app id with exactly that message. Run `desktop/packaging/install.sh`, which writes the entry, or
place one there yourself from the template in `desktop/packaging/`. The app logs the failure and
carries on: the session still works, it is just not registered as a host app, which is what the
portal's own scoping and the shortcuts' grouping use.

**Capture does not start (`OpenPipeWireRemote did not answer`).**
`OpenPipeWireRemote` returns a Unix file descriptor as `SCM_RIGHTS` ancillary data, which only a
D-Bus connection with fd passing can receive, and the portal only answers on the connection that
created the session. The KDE platform therefore runs the whole portal session on
`FdJeepneyTransport` (jeepney's threading router with `enable_fds=True`). If this message appears,
something built the session on the plain asyncio transport. Details:
`desktop-bee-plan/notes/DB-05-calibration.md`.

**Biflok says it cannot see images (`no_vision`).**
The Desktop bee runs on the `vision` model role. That role is not in the shipped role map, and an
unmapped role answers on the primary endpoint, so the bee uses whatever the primary endpoint runs.
To use a vision-capable model, set that model on the primary or fallback endpoint, or add a
`vision` role pointing at one of them under **Settings › Models & runtime → Model roles**. The
observer runs on `vision_fast`, which falls back to `vision` and then to `primary`, so a cheap
model can write the notes while a better one answers. If the chosen backend rejects image input,
the session sends `no_vision` once and the overlay says the model cannot see images, rather than
failing every turn.

**`The Biflok token is not available`.**
`keyring` could not reach a Secret Service, or the wallet is locked. Unlock KWallet and try
again. The message names the kind of failure and never the token.

**`refusing a plain ws:// connection`.**
The URL points at a host that is not this machine over plain HTTP. Use `https://` or `wss://`.

**`One request at a time: Desktop Bee is still working on the last one.`**
Biflok allows one turn per session. Wait for the reply, or press STOP.

**`Not connected to Biflok yet` in the overlay.**
There is no URL, or no token, or the server is unreachable. The log says which of the three it
was, by name and never by content.

## Checks

The client's tests run offscreen and need `LD_LIBRARY_PATH` cleared, because this shell's Qt
libraries are older than PySide6's:

```bash
cd desktop
env -u LD_LIBRARY_PATH QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q
uv run --with ruff==0.13.0 ruff check --isolated biflok_desktop_bee tests
```

The server's Desktop tests are the ones the plan's progress board lists; they need a disposable
PostgreSQL and the marker database name recorded in `desktop-bee-plan/PROGRESS.md`:

```bash
cd server
uv run --with pytest pytest -q tests/test_desktop_*.py
```

## Where the code is

| Path | What it holds |
| --- | --- |
| `desktop/biflok_desktop_bee/app.py` | The Qt bootstrap, the wiring and the clean shutdown |
| `desktop/biflok_desktop_bee/controller.py` | The four modes, the turn's client half, the kill switch |
| `desktop/biflok_desktop_bee/platform/` | The `Platform` protocol, the fake platform, the portal and KDE Wayland implementation, the KWin helper |
| `desktop/biflok_desktop_bee/capture.py` | The 1 fps pipeline, the overlay mask, the dHash and the frame ring |
| `desktop/biflok_desktop_bee/input.py` | Keysyms, combos, the allow and refuse lists, pressed-state tracking |
| `desktop/biflok_desktop_bee/safety.py` | The gate: every refusal and every confirmation |
| `desktop/biflok_desktop_bee/notes.py`, `context.py`, `observer.py` | The local store, the context each request carries, the background notes |
| `desktop/biflok_desktop_bee/client.py`, `protocol.py` | The `/v1/desktop` socket and the shared message models |
| `desktop/biflok_desktop_bee/ui/` | Tray, overlay, confirmation card, notes and settings windows |
| `desktop/packaging/` | The installer, the `.desktop` template and the icons |
| `server/biflok/desktop/` | The socket route, the turn loop, the tools, the observer, speech, settings, listings, the protocol |
| `desktop-bee-plan/` | The plan, the per-ticket progress board and the calibration notes |

The design decisions and the per-ticket status are in
desktop-bee-plan/README.md and
desktop-bee-plan/PROGRESS.md.
