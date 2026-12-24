# Desktop Bee — packaging

`install.sh` is how Desktop Bee becomes an application on this machine (04 §4.7, ticket DB-23):
it builds the project's virtual environment, installs the project into it editable, and writes
the launcher entry and the icons for the current user.

The launcher entry is not cosmetic. `org.biflok.DesktopBee.desktop` is what makes the app a
known *host app* for the portal: `org.freedesktop.host.portal.Registry.Register` is refused with
`App info not found` until the file exists (`desktop-bee-plan/notes/DB-05-calibration.md`). The
file name, `Icon=` and `StartupWMClass=` are all the app id, because that is the string Qt's
`setDesktopFileName`, the Wayland app_id, the launcher and the portal match on.

Everything here is per user. Run it as the user who will run the bee — never with `sudo`.

## What it writes

| Path | What |
| --- | --- |
| `~/.local/share/applications/org.biflok.DesktopBee.desktop` | the launcher entry (rendered from `biflok-desktop-bee.desktop`) |
| `~/.local/share/icons/hicolor/scalable/apps/org.biflok.DesktopBee.svg` | the icon, the bee art from `web/brand/mark.svg` |
| `~/.local/share/icons/hicolor/<size>x<size>/apps/org.biflok.DesktopBee.png` | 16, 22, 24, 32, 48, 64, 128 and 256 px, rendered from the SVG at install time |
| `~/.config/autostart/org.biflok.DesktopBee.desktop` | only with `--autostart` |
| `desktop/.venv/` | the virtual environment (or wherever `BIFLOK_DESKTOP_VENV` points) |

It writes nothing else. It never touches `config.toml`, `notes.db`, the portal restore token or
the Biflok token: the app owns the first three and the token stays in the Secret Service
(KWallet) — `install.sh` has no code path that reads or writes it (06 §6.5).

## Install

```bash
cd /path/to/biflok
desktop/packaging/install.sh
```

That runs, in order:

1. `uv venv --system-site-packages --python /usr/bin/python3 desktop/.venv` — system site
   packages are required: PyGObject and the GStreamer typelibs come from the distribution
   (04 §4.1). A venv that already exists is reused, not recreated.
2. `uv pip install -e desktop` — the project and its dependencies, editable, so the working copy
   is what runs.
3. The launcher entry, with `Exec` pointing at the absolute path of
   `desktop/.venv/bin/biflok-desktop-bee`, checked with `desktop-file-validate` when it is
   installed.
4. The icons: the SVG, plus the PNG sizes rendered with QtSvg from that same venv.

Between steps 2 and 3 it also runs `desktop/.venv/bin/biflok-desktop-bee --version` and stops if
that fails, so a broken environment is caught at install time instead of at first launch.

Options:

| Option | Effect |
| --- | --- |
| `--autostart` | also copy the entry into `~/.config/autostart/` (the bee starts at login) |
| `--no-autostart` | remove that copy again |
| `--dev` | install the dev extras (`pytest`, `pytest-asyncio`, `ruff`) into the venv as well |
| `--uninstall` | remove the launcher entry, the icons and the autostart copy |
| `-h`, `--help` | usage |

Re-running it is safe: the entry is written atomically and is byte-identical when nothing
changed, the icons are rewritten, and files the script did not write are left alone. Add
`--autostart` only after a first start has been granted screen-capture permission, so that no
consent dialog appears unprompted at login.

Paths can be redirected for a test run — `BIFLOK_DESKTOP_VENV`, `BIFLOK_DESKTOP_PYTHON`,
`BIFLOK_DESKTOP_APPLICATIONS_DIR`, `BIFLOK_DESKTOP_ICON_THEME_DIR`,
`BIFLOK_DESKTOP_AUTOSTART_DIR`, and `BIFLOK_DESKTOP_SKIP_VENV=1` to write the files without
touching the virtual environment. `HOME` and the `XDG_*_HOME` variables work as usual, which is
how `tests/test_packaging.py` runs every check in a throwaway `HOME`.

## Start

- From the launcher: **Desktop Bee** (KDE picks the new entry up by itself; if the menu is slow,
  run `kbuildsycoca6`).
- From a terminal:

  ```bash
  desktop/.venv/bin/biflok-desktop-bee
  ```

- The first real start asks for screen capture and remote control permission once. Approve it
  with the mouse; later starts reuse the saved consent
  (`~/.local/share/biflok-desktop-bee/portal-restore-token`, mode 600).
- Flags (04 §4.7):

  | Flag | What it does |
  | --- | --- |
  | `--fake-platform` | run against the synthetic screen: no portal, no permission, nothing real is touched |
  | `--calibrate [--scale FACTOR] [--no-clicks]` | the DB-05 pointer measurement; opens one real session |
  | `--reset-portal` | forget the restore token, so the next start asks again |
  | `--version` | print the version and exit |
  | `--verbose` | log at DEBUG (never frames or tokens; note text may appear at DEBUG) |
  | `--exit-after SECONDS` | quit by itself, for smoke tests |

  The launcher entry also carries two right-click actions: *Start with the fake platform* and
  *Forget the screen-capture permission*.

## Where the app's own files live

| Path | What |
| --- | --- |
| `~/.config/biflok-desktop-bee/config.toml` | settings; no secrets (04 §4.1) |
| `~/.local/share/biflok-desktop-bee/notes.db` | the local note store, SQLite (05 §5.1) |
| `~/.local/share/biflok-desktop-bee/portal-restore-token` | the portal consent token, mode 600 |
| `~/.local/share/biflok-desktop-bee/logs/` | rotating log; no frames, no typed text, no tokens at INFO |
| `~/.local/share/biflok-desktop-bee/debug-frames/` | only when the red debug option is on; purged after 24 h |
| the Secret Service (KWallet) | the Biflok token, under the service name `biflok-desktop-bee` |

Nothing above is created by `install.sh`; the app creates all of it on first use.

## Uninstall

```bash
desktop/packaging/install.sh --uninstall
```

That removes the launcher entry, the autostart copy and the icons, and nothing else. To remove
the rest — deliberately, by hand:

```bash
rm -rf desktop/.venv                                  # the virtual environment
rm -rf ~/.local/share/biflok-desktop-bee              # notes, restore token, logs
rm -rf ~/.config/biflok-desktop-bee                   # settings
```

The Biflok token is in KWallet, not in a file: remove the `biflok-desktop-bee` entry in
KWalletManager (or System Settings → KWallet) if you want it gone.

## Checks for this directory

```bash
bash -n desktop/packaging/install.sh
cd desktop && env -u LD_LIBRARY_PATH QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q tests/test_packaging.py
cd desktop && uv run --with ruff==0.13.0 ruff check --isolated tests/test_packaging.py
```

The test suite never touches your real `~/.local/share` or `~/.config`: every install it runs
gets `HOME=$(mktemp -d)`-style directories and a stub virtual environment.

## The icons

`icons/org.biflok.DesktopBee.svg` is a byte-for-byte copy of `web/brand/mark.svg` (the Biflok bee
mark; sha256 `343d2f08023737035a6f5da82cf32d2ab647bb3d89a871003e046f01b974e39f` when copied). The
copy exists because `web/` is another lane's directory and packaging must not depend on it being
present at install time. Copy it again if the brand mark changes — never move or symlink it.

`icons/render-icons.py` turns that SVG into the PNG sizes, using QtSvg from the installed venv
(the one SVG rasteriser the install is guaranteed to have). It forces `QT_QPA_PLATFORM=offscreen`
so rendering an icon can never open a window on your desktop. If it cannot run, `install.sh` says
so and leaves the SVG in place — KDE reads the SVG, so the launcher icon is still right.

Known limit: the mark is three bees in a hexagon, which is legible at 32 px and up and turns into
a smudge at 16 px. A dedicated small-size glyph (one bee, fewer strokes) would be better; it is
not part of this ticket.

## The `.desktop` template

`biflok-desktop-bee.desktop` is the template; it is *not* installable as it stands. Its `Exec=`
and `TryExec=` lines carry the placeholder `@EXEC@`, which `install.sh` replaces with the
absolute path of the venv's `biflok-desktop-bee` (the installed file has no placeholder left, and
the script refuses to write one that does). The header comments explain the app id; everything
else is a plain desktop entry. `TryExec` carries the same absolute path, so a launcher greys the
entry out if the virtual environment is deleted — re-running `install.sh` brings it back.

---

# DB-23 live checklist — this part needs the owner

What is verified without the owner (this working tree): `bash -n` on the script, the 19 checks in
`tests/test_packaging.py`, the whole desktop suite, ruff on the touched files, and a real clean
install — a fresh `uv venv --system-site-packages`, the editable install, the launcher entry and
the icons — in a throwaway `HOME`, with the console script answering `--version` afterwards.

What is left in DB-23 cannot be done without the owner: it needs the Biflok dev host
**deployed** with the `/v1/desktop` lane (that deployment needs the owner's go-ahead per
`AGENTS.md`), a token with `can_desktop`, and a human at the keyboard to approve the portal
dialog and to judge the answers. No agent runs this part.

Status when this was written: DB-19 (client observer), DB-20 (tray/overlay), DB-21 (notes and
settings windows) and DB-22 (voice) are still open, and the server lane is not deployed. Those
gate the live run below; DB-23's packaging half does not depend on them.

Rules that apply to every step (06 §6.5, 06 §6.6):

- Only windows you opened yourself for this test — the throwaway Kate below. Never point the bee
  at mail, chat, a signed-in browser or System Settings.
- **No screenshots of private content.** The evidence is a written line in `PROGRESS.md`, never an
  image of the screen. If a screenshot is worth keeping, it may show only the fake platform
  (`--fake-platform`) or the empty throwaway window.
- The KDE screencast indicator stays visible; do not hide it.
- Never paste a token, a note text with personal content, typed text or a frame into a report,
  a commit or an issue. Note text is fine to quote only when it describes the throwaway window.

## Before you start

- [ ] The Biflok dev host is deployed and `/v1/desktop` answers (server lane, DB-07 and later).
- [ ] A Biflok token with `can_desktop` exists (Settings → API tokens), bound to your person.
- [ ] `desktop/packaging/install.sh` has been run by you, as you, and **Desktop Bee** appears in
      the launcher with a bee icon.
- [ ] `desktop/.venv/bin/biflok-desktop-bee --version` prints a version.
- [ ] A smoke run that touches nothing real:
      `desktop/.venv/bin/biflok-desktop-bee --fake-platform --exit-after 5` starts and quits.
- [ ] A throwaway Kate window is open on a **new empty document** — no personal files, and its
      path is under `/tmp/` (for example `/tmp/biflok-bee-check/`).

## The live scenario (run once, top to bottom)

- [ ] **1. Start for real** — `desktop/.venv/bin/biflok-desktop-bee`.
- [ ] **2. Consent** — approve the portal dialog once (whole monitor + remote control).
      Declining is also a valid pass for "the dialog appears"; note which you chose.
- [ ] **3. Tray** — the icon appears and shows the idle/watching state (DB-20).
- [ ] **4. "What's on my screen?"** — asked with the throwaway Kate window in front.
  - [ ] The answer names Kate and what is in it (an empty document, say).
  - [ ] Record the first sentence of the answer — or a one-line summary of it — in `PROGRESS.md`.
- [ ] **5. The typing task** — ask: **"Type 'hello bee' in the Kate window and save it as
      /tmp/biflok-bee-check/bee.txt"**.
  - [ ] The bee types into Kate; the text lands in the document (watch it happen).
  - [ ] Saving goes through Kate's own save dialog or save shortcut; the bee does not invent a shell.
  - [ ] **You** confirm the result — not the bee:
        `cat /tmp/biflok-bee-check/bee.txt` prints `hello bee`.
  - [ ] Record: worked / worked after a second try / failed, with one line of what went wrong.
- [ ] **6. Watching for 5 min** — press *Start watching*, then do harmless work in the throwaway
      window (type a few lines, switch between two innocuous windows).
  - [ ] Between 3 and 15 notes appear in the notes window — sensible ones, describing what you did,
        not guesses (DB-18/DB-19).
  - [ ] Record the count, and one note verbatim **only** if it mentions nothing personal.
- [ ] **7. STOP mid-task** — ask for something long ("type three short paragraphs about bees") and
      press STOP while it is typing; the global hotkey, the overlay's STOP button and the tray's
      Stop item each count as one try (DB-17/DB-20).
  - [ ] Typing stops immediately, no further action reaches the screen, the UI says "Stopped".
  - [ ] After the run the log holds no typed text:
        `grep -c 'hello bee' ~/.local/share/biflok-desktop-bee/logs/*` is `0`.
  - [ ] Record: how many presses it took, and whether the turn was refused afterwards.
- [ ] **8. Second start** — quit, then start again: no consent dialog the second time (the restore
      token is reused; DB-05 proved this for the session, this proves it for the whole app).
- [ ] **9. Clean up** — close Kate without saving anything you did not mean to keep, and delete
      `/tmp/biflok-bee-check/`.

## What to record, and where

- [ ] `desktop-bee-plan/PROGRESS.md`, DB-23 row: status (`done` only if every box above is
      ticked), commit (the lead fills it in), notes = one line per step with its result, e.g.
      `live: consent ok, screen answer ok, type+save ok (2nd try), 7 notes in 5 min, STOP 1 press`.
- [ ] The long form goes in `desktop-bee-plan/notes/DB-23-live.md`: a table with one row per step
      above, the exact commands you ran, counts (notes, presses), and anything that failed with
      the error text. No images, no token, no frames.
- [ ] Anything that failed becomes its own ticket or a note on the ticket it belongs to — do not
      quietly widen DB-23.
