"""The Desktop bee's `desktop.*` tools, and the server read tools a desktop turn may call.

02-protocol.md's tool table is the contract. Every row is a pydantic argument model here and a
run-scoped :class:`~biflok.tools.registry.Tool` built per turn, the way ``notify_decide_tool``
and ``life_note_tool`` are built per Hive run: the handler asks the connected client to run the
tool and waits for its ``action.result`` (``sessions.DesktopSession.request_action``, 30 s by
02). The server never moves a mouse or types a key itself, so none of these tools is ever put
in the household registry, the Hive action registry or MCP's ``tools/list``; a turn only gets
them from :func:`desktop_tools`, which only :mod:`biflok.desktop.loop` calls.

Three rules from the plan live here rather than in the prompt:

* ``allow_actions:false`` (the overlay's "Let it drive" switched off) offers ``desktop.look``,
  ``desktop.zoom`` and ``desktop.ask_user`` and nothing else (06 §6.1).
* ``needs_confirmation`` is true when the tool is listed in ``desktop.confirm_tools`` or the
  model marked the call ``irreversible: true`` (02, 06 §6.4) — the server forces the question
  even when the client would not have asked it.
* A declined action is remembered, so the same call is answered "do not repeat it" instead of
  asking the user a second time (02: "the model must not retry the same action").

Nothing here writes a frame, a note, typed text or a token anywhere (06 §6.5): a frame the
client sends is checked by :func:`biflok.images.checked` and handed to
:func:`biflok.images.attach`, and a result's words are bounded before the model reads them.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
from collections.abc import Awaitable, Callable, Iterable
import json
import re
import logging
from dataclasses import dataclass, field
from time import monotonic
from typing import Any, Literal
from uuid import uuid4

from pydantic import ConfigDict, Field, field_validator, model_validator

from .. import images
from ..hive.runner import tool_granted
from ..tools.registry import Registry, Tool, ToolArguments, ToolOutput
from . import protocol, vision
from .settings import DesktopSettings

LOGGER = logging.getLogger("biflok.desktop")

#: The tool that ends a turn, and the two that may act while actions are switched off.
DONE_TOOL = "desktop.done"
LOOK_TOOL = "desktop.look"
MOVE_TOOL = "desktop.move"
ASK_USER_TOOL = "desktop.ask_user"
ZOOM_TOOL = "desktop.zoom"
PASSIVE_TOOLS = frozenset({LOOK_TOOL, ZOOM_TOOL, ASK_USER_TOOL})
#: Answered here from the newest frame; the client never hears of it.
SERVER_TOOLS = frozenset({ZOOM_TOOL})

#: What a declined `action.result` carries (02), casefolded for comparison.
DECLINED = "user declined"

#: How much longer the tool may wait than the action itself, so the action's own timeout
#: (30 s) is what ends a silent client and never the executor's.
RESULT_GRACE_SECONDS = 5.0
#: How long the second, close-up look at a click's target may take before the click goes
#: where the model first pointed.
REFINE_SECONDS = 10.0
#: An answer this near the side of a close-up (on its 0-1000 grid) is on something cut off there.
CLOSE_UP_EDGE = 120
#: The most client actions one call makes: click the field, select what is in it, type.
MAX_CLIENT_ACTIONS = 3

#: The same action this many times with nothing changing on screen is not run again.
MAX_FRUITLESS = 2
#: Close-ups the model may take before it acts again. Looking is never "stuck", so without a
#: limit a turn that found no way on zoomed until its steps ran out.
MAX_ZOOMS = 6
ZOOMED_ENOUGH = (
    "You have zoomed enough and the screen has not changed. Do not zoom again: act on what you "
    "have seen, or tell the user what you see and what you need."
)
#: The loop's patience with a click that changed nothing: a busy program reacts late.
SLOW_PROGRAM_SECONDS = 2.0
#: Clicks on one place in a turn. Click, Escape, click again changes the screen each time, so
#: only counting shows that it goes nowhere.
MAX_CLICKS = 5
STRAYED = (
    "Your click landed in another program: {now} is in front now, {before} was before. If you did "
    "not mean that, call desktop.open with {before} and click only inside its window."
)
#: The same after Return, which opens the selected file when no name is being typed.
OPENED_OTHER = (
    "That key opened another program: {now} is in front now, {before} was before. If the task does "
    "not need {now}, press nothing here and call desktop.open with {before}."
)
#: Said after "Move Here" on a drop: the model took the file's absence for a failure, or for a
#: file that never was there, and went looking for it.
MOVE_HERE = re.compile(r"\b(?:move here|flyt hertil)\b", re.IGNORECASE)
MOVED = (
    "The move was carried out. What you moved is gone from this folder because it is now in the "
    "one you dropped it on. Do not look for it here and do not undo it. If nothing else was "
    "asked, call desktop.done and say it was moved."
)
COPY_HERE = re.compile(r"\b(?:copy here|kopi[eé]r hertil)\b", re.IGNORECASE)
COPIED_HERE = (
    "The copy was made: it is in the folder you dropped it on, and the file here stays where it is. Do "
    "not do it again. If nothing else was asked, call desktop.done."
)
#: A text box is wide and its label is beside it, so a close-up of its middle has no label and shows a
#: neighbour instead. The first point is often beside the box too, so it is looked for in the whole
#: window in front, which found it in all of 25 tries.
FIELD = re.compile(r"\b(?:field|text ?(?:box|area)|input|(?:address|search|location) (?:bar|box))\b", re.IGNORECASE)
#: A small thing in or beside a text box still gets the second look.
IN_FIELD = re.compile(r"\b(?:buttons?|icons?|arrows?|cross|menus?|items?|suggestions?|results?|links?|tabs?)\b", re.IGNORECASE)
#: The same text typed this often in a turn went somewhere wrong each time.
MAX_SAME_TEXT = 4
SAME_TEXT = (
    "Not typed: you typed exactly this {count} times already. If it is in the field, go on from there. If "
    "it had no effect, use another way: another button, menu or shortcut."
)
#: Keys that do the same thing again are not pressed over and over.
SINGLE_KEYS = frozenset({"return", "enter", "escape", "esc"})
MAX_SAME_KEY = 3
SAME_KEY = (
    "This key was not pressed: you pressed it {count} times in a row already. Look at what is in "
    "front now and do something else."
)
#: A summary that points at the screen instead of giving the answer, sent back once.
POINTS_AT_SCREEN = re.compile(
    r"\b(?:is|are) (?:now |clearly |also )*(?:visible|shown|displayed|on (?:the |your )?screen)\b(?![:,]? *[\"“'‘:])",
    re.IGNORECASE)
ASKED = re.compile(
    r"\b(?:tell me|what|which|who|when|where|how (?:many|much|long|old|big)|read (?:me|out)|find out"
    r"|fortæl|hvad|hvilke[nt]?|hvem|hvornår|hvor|læs|find ud af)\b", re.IGNORECASE)
#: A quote or a number, which is what an answer read off the screen has and an aside does not.
CONCRETE = re.compile(r"[\"“”„]|\d")
WRITE_IT_OUT = (
    "The user reads only your reply, not the screen, and that reply did not contain the answer. "
    "Look at the picture and call desktop.done with the answer itself written out: the words, name "
    "or number."
)
#: A question about which of several options is the chosen one. Where the page marks none, a small
#: model names the first one and invents a "highlighted border", so its answer is checked.
WHICH_CHOSEN = re.compile(
    r"\b(?:(?:which|what)\b[^.?!]*\b(?:selected|chosen|picked|active|in use|ticked|checked|enabled|highlighted|turned on)"
    r"|(?:tell me|what(?:'|’)?s|what is|which is|name|read(?: me| out)?)\b[^.?!]*\b(?:selected|chosen|active|current(?:ly)?)\b"
    r"|\b(?:hvilke[nt]?|hvad|fortæl|hvem)\b[^.?!]*\b(?:valgt|markeret|aktivt?|i brug|slået til|afkrydset)\b)",
    re.IGNORECASE)
#: A number of selected things is no question about which one is marked.
HOW_MANY = re.compile(r"\b(?:how many|hvor mange)\b", re.IGNORECASE)
#: What makes a sentence of the reply about the choice, and what makes it a denial. A reply that only
#: admits that no choice can be seen is right as it is; one with a denial about something else is not.
CHOICE = re.compile(r"\b(?:select|chosen|pick|activ|in use|tick|check|enabl|highlight|mark|current|indicat|valgt|afkryds|i brug)", re.IGNORECASE)
DENIAL = re.compile(r"\b(?:no|not|none|nothing|cannot|without|unable|ikke|ingen|intet)\b|n(?:'|’)t\b", re.IGNORECASE)
#: How a file manager marks a file: a selected one is filled, a frame alone is the keyboard focus.
FOCUS_MARK = "coloured border"
FILE_ASKED = re.compile(r"\b(?:files?|folders?|filer?|filen|mapper?|mappen)\b", re.IGNORECASE)
NO_FILE_MARKED = (
    "That answer was checked: no file or folder in this picture is selected. A thin frame around one is "
    "only the keyboard focus; a selected one has a filled background. Call desktop.done and say that "
    "nothing is selected, unless you see one that is filled."
)
NO_FILE = "No file or folder is selected in the part of the list I can see."
#: A small model cannot tell a radio button that is on from one that is off in a dark theme, so the
#: pixels in the circle decide: one that is on has a dot in it. How uneven the inside must be, and how
#: much more than every other option's.
RADIO_MARK = "filled radio button"
RADIO_TARGET = "the small round radio button left of the text '{name}'"
RADIO_DOT = 18.0
RADIO_TIMES = 2.5
MAX_RADIOS = 6
RADIO_ON = (
    "That answer was checked on the pixels: the radio button that is on is {name}. Call desktop.done "
    "and answer with that."
)
RADIO_REPLY = "The option that is selected is {name}."
#: How long that check may take, and how often it sends the model back before it answers itself.
MARKS_SECONDS = 30.0
MAX_CHECKS = 2
NO_MARK = "none"
#: How far below a window's top edge its title bar is, in frame pixels.
TITLE_BAR = 8
SCREEN_MOVED = (
    "The screen has changed since the picture you answered from; this is what it shows now. Answer the "
    "user's question from this picture only."
)
NOT_MARKED = (
    "That answer was checked: in this picture none of these options is marked as the chosen one: {names}. "
    "Being first in the list is no mark. If the list goes on, scroll up to its start and then down, and "
    "look for one option with a coloured border, a check mark or a bold name that the others do not have. "
    "If you find it, leave it in the picture and call desktop.done with its name. If you do not, call "
    "desktop.done and say that the page does not show which one is selected. Do not guess."
)
#: Said once scrolling up and scrolling down both bring nothing new.
ALL_SEEN = (
    "Checked: you have now seen the whole list and no option in it is marked as the chosen one. Call "
    "desktop.done now and say that the page does not show which one is selected."
)
#: Said with each scroll after that: with the marked option in the middle of the picture a small model
#: still scrolled past it.
MARK_HERE = (
    "Checked: {names} is marked as the chosen one in this picture ({mark}). If that answers the user's "
    "question, call desktop.done now and say so."
)
#: How many more scrolls that search makes after each of the model's own.
MAX_LOOK_ALONG = 8
NO_MARK_HERE = "Checked: none of the options in this picture is marked as the chosen one: {names}. Scroll {onward} for the rest."
#: Looking for the marked option as a word: a page seldom has one for it.
WORD_SEARCH = frozenset({"ctrl+f", "ctrl+u"})
MARKS_ARE_SEEN = (
    "Not pressed: which option is selected is not a word on the page or in its source. Look at the options "
    "themselves. If none in the picture has a coloured border, a check mark or a bold name, scroll down "
    "over them with desktop.scroll: the result says which one is marked."
)
UNCHECKED = "(I could not double-check this on the screen, so it may be wrong.)"
CANNOT_TELL = (
    "I can't tell which one is selected: none of the options I can see is marked. I can see {names}."
)
#: Targets in a menu or dialog, which may hang outside the program's window. Asked for one that is
#: not in the picture, the model points at the button that opens it, so these are not looked for.
IN_POPUP = re.compile(r"\b(?:items?|options?|entry|dialog|pop-?up|submenu|(?:open|context) menu)\b",
                      re.IGNORECASE)
#: Keys that put the focus in an address bar with all of it selected, and what goes in one.
ADDRESS_KEYS = frozenset({"ctrl+l", "alt+d"})
ADDRESS = re.compile(r"(?:~|/|https?://|www\.)\S*", re.IGNORECASE)
#: What a small model does not know by itself about a program, said with the picture that needs it:
#: the same words in the system prompt went unused. By the last part of the program's name: on the
#: first result with it in front, and after a key. Orders, not explanations: "click
#: Close now" is followed, "Close closes a pane" is not. F3 does not close Dolphin 25.12's split view.
_OFFICE = (
    "LibreOffice: ctrl+o opens a file; type its whole path, such as ~/Documents/name.ods, and press "
    "Return. If a window 'Welcome to LibreOffice' is in front, press Escape first."
)
_BROWSER = {"": (
    "Browser: to open a file on this computer press ctrl+l, type its path starting with ~/, such as "
    "~/Documents/page.html, and press Return. Never guess the name of the home folder."
)}
PROGRAM_TIPS = {
    "dolphin": {
        "": (
            "Dolphin: press ctrl+3 for the list view. Only that view shows the size and date of "
            "every file, so use it to compare files instead of clicking them one by one. To select "
            "several files, click the first, then click each other one with ctrl: true. To move a file "
            "into another folder: click it, press ctrl+x (ctrl+c to copy it instead), "
            "double-click that folder so the title shows its name, press ctrl+v."
        ),
        "ctrl+3": (
            "Modified and Size are cut off when two file panes are open side by side. If you see "
            "two panes, click the toolbar button 'Close' now, before anything else: it is right of "
            "the two address bars, below the title bar. That closes one pane, not the window, and "
            "can be undone (irreversible: false). Then all columns show: click the header Modified "
            "for the newest or Size for the largest. Folders come first in the list and are not "
            "files. 1 MiB is more than 900 KiB."
        ),
        "ctrl+x": (
            "It is ready to paste. Now open the folder it must go into (double-click it), and only "
            "then press ctrl+v. Pasting here would put it back where it is."
        ),
    },
    "kate": {
        "": (
            "Kate: to go to a line press ctrl+g, type its number and press Return. ctrl+r opens Replace at "
            "the bottom (ctrl+h does not): type the word in the Find field, the new word in the Replace "
            "field, then click Replace All. To count a word, do the same and click Find All: it says how "
            "many there are. To delete a line, click in it and press Home, then shift+Down, then Delete."
        ),
        "ctrl+h": (
            "This does not open Replace in Kate, and typing now goes into the file. Press ctrl+r: the Find "
            "and Replace fields then show at the bottom."
        ),
        "ctrl+l": "This does nothing in Kate, and typing now goes into the file. To go to a line press ctrl+g.",
        "ctrl+f": (
            "This bar finds one place at a time and does not count. To count a word press ctrl+r now, type "
            "it in the Find field and click Find All: that says how many there are."
        ),
    },
    "kcalc": {
        "": (
            "KCalc: type the whole sum in one go and press Return. For decimals use the sign on the "
            "button beside 0; if that is a comma, a full stop is ignored. A square root is a power: type "
            "2025^(1/2). It does not know sqrt. Escape clears it."
        ),
    },
    "konsole": {
        "": (
            "Terminal: find and ls -A also list hidden files, whose names start with a dot. To leave "
            "them out of a count: find ~/Downloads -maxdepth 1 -type f -not -name '.*' | wc -l"
        ),
    },
    "libreoffice-calc": {
        "": _OFFICE + (
            " ctrl+Home goes to cell A1. Type a value and press Return: that fills the cell and goes to "
            "the one below, so a column needs no clicks. A formula starts with =, as in =SUM(A1:A3)."
        ),
    },
    "libreoffice-writer": {
        "": _OFFICE + (
            " ctrl+b turns bold on before you type and off after. ctrl+shift+s saves under a new name."
        ),
    },
    **{name: _BROWSER for name in ("librewolf", "firefox", "google-chrome", "chromium", "brave-browser",
                                   "vivaldi-stable")},
}
#: Programs in which ctrl+a selects a whole sheet, so typing over a cell must not start with it.
SHEETS = frozenset({"libreoffice-calc"})
#: An address on this computer as a small model writes it, with a home folder it made up. The app
#: puts the real one in for `file://~/`.
LOCAL_ADDRESS = re.compile(
    r"(?:file://)?(?:~|/home/(?:user|username|your[-_]?(?:user)?name|me)|/home/\$USER|\$HOME)/(\S.*)", re.IGNORECASE)
#: A point without a name gets no second look, and typing after a missed click goes nowhere.
NAME_THE_FIELD = (
    "Not typed: say in target which field you mean, by its label, such as 'the Last name field', and "
    "give x and y again. When the right field already has the focus, leave out x and y."
)
#: What was in the window a turn leaves for another program, read out for it: only the newest picture
#: stays, and a small model made up the numbers it had seen in an earlier one, also when told to note them.
NOTE_SECONDS = 15.0
MAX_NOTE = 2000
LEFT_WINDOW = (
    "Copied from the window you just left, whose picture is gone. Use these exact words and numbers; do "
    "not go back to look."
)
#: Copying never shows on the screen. Told that nothing changed, the model said it had failed.
COPY_KEYS = frozenset({"ctrl+c", "ctrl+insert", "ctrl+shift+c"})
COPIED = (
    "Copied, if the right thing was selected; a copy never shows on the screen. Do not copy again. Open "
    "the place it must go to (double-click a folder: one click only selects it) and press ctrl+v there."
)
#: A move done with a copy leaves the file in both places.
MOVE_ASKED = re.compile(r"\b(?:move|flyt)\b", re.IGNORECASE)
MOVE_NOT_COPY = (
    "Copied, but the user asked to move something. If that is this, press ctrl+x now instead: a copy leaves "
    "the old one behind."
)
#: A window that greets instead of the program itself, and holds the keyboard.
GREETING = re.compile(r"\s*(?:welcome to|tip of the day|velkommen til|dagens tip)\b", re.IGNORECASE)
GREETED = (
    "The window '{title}' is in front of the program and takes every key. Press Escape to close it, or "
    "click its close button, and then go on."
)
KEYS_GO_TO = (
    " Keys go to the window in front, '{title}'. If that is not the one you mean, click in the right one; "
    "if it is a dialog you do not need, press Escape."
)
#: The same steps in the same order, twice, ending on the same screen, are not begun a third time.
MAX_ROUND = 6
LOOPED = (
    "Not run: you have done these same steps twice and the screen is back where it was, so a third time "
    "will not help. Do something else: another menu or button, or a click where the text must go. "
    "If there is no other way, call desktop.done and say what is done and what is not."
)
#: The programs whose file list is copied out as text, after ctrl+3 or a click on one of these.
#: From the picture alone a small model called a folder with a file's name the newest file, and
#: kept to it when told; copying the rows out it does without mistakes.
LISTS_FILES = frozenset({"dolphin"})
#: A single click in a file list, by what the model meant with it: it opened folders and gathered files so.
SEVERAL_ASKED = re.compile(r"\b(?:together|both|several|at once|sammen|begge|flere)\b", re.IGNORECASE)
FOLDER = re.compile(r"\b(?:folder|directory|mappe|mappen)\b", re.IGNORECASE)
#: What a small model says it does with a click, while it leaves out ctrl or the second click.
ADDS = re.compile(r"\b(?:add|also|as well|both|together|tilføj|også|begge)\b", re.IGNORECASE)
SIDEBAR = re.compile(r"\b(?:side ?bar|places|panel|sidepanel|steder)\b", re.IGNORECASE)
OPENS = re.compile(r"\b(?:open|enter|go (?:in)?to|åbn|gå til)\b", re.IGNORECASE)
ONLY_SELECTED = (
    "One click only selects a folder. If you meant to open it, click it with count: 2. It is open when "
    "the window title shows its name."
)
ONE_SELECTED = (
    "A click without ctrl selects this one file and lets go of every other. To add the next file, click "
    "it with ctrl: true."
)
LIST_KEYS = frozenset({"ctrl+3"})
LIST_CLICK = re.compile(r"\b(?:close|modified|date|size)\b", re.IGNORECASE)
#: How long reading the rows may take, and how many are kept.
READ_SECONDS = 12.0
MAX_ROWS = 60
#: What a size looks like in the row of a file and in that of a folder.
FILE_SIZE = re.compile(r"\d[\d.,\s]*\s*(?:B|bytes?|[KMGT]i?B)", re.IGNORECASE)
FOLDER_SIZE = re.compile(r"\d[\d.,\s]*\s*items?|empty", re.IGNORECASE)
ROW_DATE = re.compile(r"(\d{1,4})[/.-](\d{1,2})[/.-](\d{1,4})\D+(\d{1,2})[.:](\d{2})")
ROWS_READ = (
    "The rows in the picture, as text, with the newest, oldest, largest and smallest of them "
    "already worked out. If this answers the user's question, call desktop.done now with the "
    "name, size and date as written here; there is no need to sort. Only what is under 'files' "
    "is a file. If the list goes on below the picture, scroll first."
)
#: Not solved by selecting everything first: in a document that would overwrite all of it.
#: Said after a scroll, which leaves the pointer in the middle of the list.
HOVERED = (
    "The item under the pointer may have a frame or extra buttons only because the pointer is "
    "there. Do not report that item as selected."
)
#: Said once a save dialog is in front, which opens in whatever folder was used last.
SAVE_DIALOG = re.compile(r"\s*(?:save|export|gem|eksport[ée]r)\b", re.IGNORECASE)
SAVE_WHERE = (
    "This dialog saves in the folder it shows now. To save somewhere else, type the whole path in "
    "the Name field, replacing what it holds, such as ~/Downloads/name.txt."
)
#: Said when a click brings back a screen the same click has brought before.
SEEN_BEFORE = (
    "You have been here before: this click showed exactly this screen earlier. Click an item you "
    "can read in it now, or try a place you have not opened yet. If the thing is in none of them, "
    "call desktop.done and say it was not found."
)
#: This many clicks in a row that showed nothing new end the walking in circles.
MAX_REVISITS = 4
CIRCLES = (
    "This was not run: your last clicks only went back to screens you have already seen. What you "
    "look for is not there. Call desktop.done now and tell the user what you did and did not find."
)
#: Said when a program could not be opened.
NOT_OPENED = (
    "Do not try this name again. Use the plain name of the kind of program, such as System "
    "Settings, Calculator, Text Editor or Terminal, or tell the user it is not installed."
)
#: This many names that open nothing, and the program is not there. A small model tried it by every year.
MAX_NOT_OPENED = 4
NOT_INSTALLED = (
    "Not tried: {count} names did not open anything, so the program is not installed. Call desktop.done and "
    "say so. Do not open another program in its place unless the user asked for one like it."
)
INSIDE_ADDRESS = (
    "If that was an address bar, the click put the text inside the old address. Press ctrl+l and "
    "call desktop.type again without x and y: that replaces the whole address."
)
#: Switching windows changes the screen every time, so it never looks stuck: this many in a row
#: and the model is sent to `desktop.open`, which raises a window by its program's name.
MAX_SWITCHES = 3
SWITCH_KEYS = frozenset({"alt+tab", "alt+shift+tab", "shift+alt+tab", "meta+tab", "super+tab"})
SWITCH_NOTE = (
    "You have switched windows several times without finding the right one. Do not press it "
    "again: call desktop.open with the program's name, which brings its window to the front."
)
#: Two points this close on the grid are the same place when a repeat is counted.
SAME_PLACE = 15
#: The tools whose repeat is waiting or looking, not being stuck.
NEVER_FRUITLESS = frozenset({LOOK_TOOL, ASK_USER_TOOL, "desktop.wait", "desktop.open"})

#: What the model reads about the picture that came back after an action.
SCREEN_NOTES = {
    vision.UNCHANGED: (
        "Nothing on the screen changed. The action probably missed or had no effect: look at "
        "the picture and try something else, do not repeat it."
    ),
    vision.DETAIL: (
        "The action did something: a small detail on the screen changed. If that is the result "
        "you wanted, go on or finish; do not do it again."
    ),
    vision.CHANGED: "The screen changed.",
}
#: Large movement on the screen, none of it in the window the action was for.
ELSEWHERE = (
    "Nothing changed in the active window; something else on the screen did. Unless you see the "
    "result you wanted in the picture, the action had no effect: try something else."
)
SCROLL_UNCHANGED = (
    "Nothing moved: this is the end of the page, or the pointer is not over something that "
    "scrolls. Do not scroll the same way here again."
)
STUCK_NOTE = (
    "Not run: you already did exactly this and nothing on the screen changed. Choose another "
    "way: another element, a keyboard shortcut, desktop.open, or desktop.ask_user."
)

#: Refused calls in a row, with nothing run between them, before the task has to end with what it
#: has: a small model asks for the same refused click until its steps run out.
MAX_REFUSED = 3

#: Bound on any text the client sends back in `error`, `note` or a window title.
MAX_RESULT_TEXT = 500
#: Bound on a `desktop.done` summary, which becomes the reply the person reads.
MAX_SUMMARY_CHARS = 1000
#: Bound on the overlay's line for one action (`why`, 02 caps it at 120).
WHY_MAX_CHARS = protocol.WHY_MAX_LENGTH

#: What the loop sends as `turn.status` while an action runs (`acting`, `waiting_user`).
Status = Callable[[str], Awaitable[None]]

#: Copy out the rows of the file list in a picture, as `name | size | modified`.
Read = Callable[[str], Awaitable[list[str]]]

#: Copy out of a picture what the rest of a task needs: (picture, task) -> its text.
Note = Callable[[str, str], Awaitable[str]]

#: List the options a question is about in a picture, as (name, how it is marked) pairs.
Marks = Callable[[str, str], Awaitable["list[tuple[str, str]]"]]

#: Point again on a close-up: (close-up picture, what to find) -> a point on its grid, or None.
Refine = Callable[[str, str], Awaitable["tuple[float, float] | None"]]


# -- Argument models (02's table) ------------------------------------------------------------


class DesktopArguments(ToolArguments):
    """The two optional fields every acting `desktop.*` tool takes (02).

    ``why`` is the one line the overlay shows beside the action; ``irreversible`` is the
    model's own statement that the action sends, submits, posts, buys, pays, deletes or
    changes settings, which makes the server insist on a confirmation.
    """

    why: str | None = Field(
        default=None, description="One short line for the user, for example 'Open the Downloads folder'.",
    )
    irreversible: bool = Field(
        default=False,
        description="True when this action sends, submits, posts, buys, pays, deletes or changes settings.",
    )

    @field_validator("why", mode="before")
    @classmethod
    def _shorten(cls, value: Any) -> Any:
        """Squeeze the overlay's line into one line of its own length: never fail an action."""
        if not isinstance(value, str):
            return value
        return " ".join(value.split())[:WHY_MAX_CHARS] or None


def _grid(axis: str) -> Any:
    """A coordinate on the 0-1000 grid over the frame; the server turns it into pixels."""
    edges = "0 is the left edge, 1000 the right edge" if axis == "x" else (
        "0 is the top edge, 1000 the bottom edge")
    return Field(ge=0, le=vision.GRID, description=f"{axis} on the 0-1000 grid: {edges}.")


def _numbers(value: Any) -> list[float] | None:
    """The numbers in one coordinate argument, however the model wrote them."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return [value]
    if isinstance(value, str):
        value = [part for part in value.strip().strip("[]()").replace(",", " ").split()]
    if not isinstance(value, (list, tuple)) or not value:
        return None
    try:
        return [float(part) for part in value if not isinstance(part, bool)]
    except (TypeError, ValueError):
        return None


def tidy_point(values: dict[str, Any], x_key: str = "x", y_key: str = "y") -> dict[str, Any]:
    """Accept the shapes small models write a point in.

    Seen live: the whole point in ``x`` as ``[512, 300]``, a box ``[x1, y1, x2, y2]`` instead
    of its centre, numbers as strings and fractions of a grid step. Refusing those costs a
    step and teaches the model nothing; what they mean is not in doubt.
    """
    values = dict(values)
    first, second = _numbers(values.get(x_key)), _numbers(values.get(y_key))
    if first is not None and len(first) == 4:
        first, second = [(first[0] + first[2]) / 2], [(first[1] + first[3]) / 2]
    elif first is not None and len(first) == 2:
        first, second = [first[0]], [first[1]]
    for key, found in ((x_key, first), (y_key, second)):
        if found is not None and len(found) == 1 and abs(found[0]) < 1e6:
            values[key] = round(found[0])
    return values


def _requires_target(schema: dict[str, Any]) -> None:
    """Ask the model for ``target`` without refusing a call that left it out.

    Naming the target before pointing at it is what makes a small model look for it.
    """
    schema["required"] = ["target", *[name for name in schema.get("required", ())
                                      if name != "target"]]


TARGET_DESCRIPTION = (
    "Write this first: exactly what you act on, by its text or icon and where it is, for "
    "example 'the Save button at the bottom right of the Preferences dialog'."
)


class PointArguments(DesktopArguments):
    """What every tool that acts at one point takes: the target in words, then its place."""

    model_config = ConfigDict(json_schema_extra=_requires_target)

    target: str = Field(default="", max_length=300, description=TARGET_DESCRIPTION)

    @model_validator(mode="before")
    @classmethod
    def _tidy(cls, values: Any) -> Any:
        return tidy_point(values) if isinstance(values, dict) else values

    @field_validator("target", mode="before")
    @classmethod
    def _one_line(cls, value: Any) -> Any:
        return _squeezed(value)[:300] if isinstance(value, str) else value


def _squeezed(value: Any) -> Any:
    """Collapse an argument's whitespace; the tool's own meaning is unchanged by it."""
    return " ".join(value.split()) if isinstance(value, str) else value


class LookArguments(ToolArguments):
    """`desktop.look` asks for a fresh frame and does not touch the screen.

    Models pass the `why` every other desktop tool takes; refusing it as invalid denied every
    look in live runs and left the bee clicking blind, so it is accepted and only shown.
    """

    why: str | None = Field(default=None, description="Optional: what you want to check.")


class ZoomArguments(PointArguments):
    """`desktop.zoom`: a close-up of one part of the newest frame, for reading it."""

    x: int = _grid("x")
    y: int = _grid("y")


class ClickArguments(PointArguments):
    """`desktop.click`: one to three clicks of a mouse button at a point."""

    x: int = _grid("x")
    y: int = _grid("y")
    button: Literal["left", "right", "middle"] = Field(default="left", description="Which button.")
    count: int = Field(
        default=1, ge=1, le=3,
        description="1 for a click, 2 for a double-click (opens a file), 3 selects a line.",
    )
    ctrl: bool = Field(
        default=False, description="True to hold Ctrl: adds a file to those already selected.",
    )


class MoveArguments(PointArguments):
    """`desktop.move`: hover the pointer over a point without clicking."""

    x: int = _grid("x")
    y: int = _grid("y")


class DragArguments(DesktopArguments):
    """`desktop.drag`: hold the left button from one point to another."""

    x1: int = _grid("x")
    y1: int = _grid("y")
    x2: int = _grid("x")
    y2: int = _grid("y")

    @model_validator(mode="before")
    @classmethod
    def _tidy(cls, values: Any) -> Any:
        if not isinstance(values, dict):
            return values
        return tidy_point(tidy_point(values, "x1", "y1"), "x2", "y2")


class ScrollArguments(PointArguments):
    """`desktop.scroll`: turn the wheel over a point, in a direction the model names.

    The wire keeps signed ``dx``/``dy`` steps; a small model gets the sign wrong and scrolls
    the wrong way for a whole turn, so it says the direction instead.
    """

    x: int = _grid("x")
    y: int = _grid("y")
    direction: Literal["down", "up", "left", "right"] = Field(
        description="'down' shows what is further down the page, 'up' what is above.",
    )
    amount: int = Field(default=5, ge=1, le=10, description="Wheel steps: 3 a little, 10 a page.")

    def steps(self) -> dict[str, int]:
        """The wheel steps the client turns: positive is down and right."""
        signed = self.amount if self.direction in ("down", "right") else -self.amount
        return {"dx": 0, "dy": signed} if self.direction in ("up", "down") else {
            "dx": signed, "dy": 0}


class FieldArguments(DesktopArguments):
    """What typing takes besides the text: which field to click first, and whether to empty it."""

    model_config = ConfigDict(json_schema_extra=_requires_target)

    target: str = Field(
        default="", max_length=300,
        description="Write this first: the field to type in, by its label, or 'focused'.",
    )
    x: int | None = Field(
        default=None, ge=0, le=vision.GRID,
        description="With y: click this point on the 0-1000 grid first, to focus the field.",
    )
    y: int | None = Field(default=None, ge=0, le=vision.GRID, description="See x.")
    replace: bool = Field(
        default=False, description="True to select what the field holds and type over it.",
    )

    @model_validator(mode="before")
    @classmethod
    def _tidy(cls, values: Any) -> Any:
        return tidy_point(values) if isinstance(values, dict) else values

    @model_validator(mode="after")
    def _whole_point(self) -> "FieldArguments":
        if (self.x is None) != (self.y is None):
            raise ValueError("give both x and y, or neither")
        return self


class TypeArguments(FieldArguments):
    """`desktop.type`: type text, exactly as given, into the focused or the named field."""

    text: str = Field(
        min_length=1, max_length=protocol.TYPE_TEXT_MAX_LENGTH,
        description="Exactly what to type, up to 500 characters.",
    )


class KeyArguments(DesktopArguments):
    """`desktop.key`: press one key or a combo such as 'ctrl+l', 'Return' or 'alt+tab'."""

    keys: str = Field(
        min_length=1, max_length=64,
        description="A key name or combo, for example 'Return', 'ctrl+l' or 'alt+tab'.",
    )

    @field_validator("keys", mode="before")
    @classmethod
    def _squeeze(cls, value: Any) -> Any:
        return _squeezed(value)


class TypeSubmitArguments(FieldArguments):
    """`desktop.type_submit`: type text and press Return — the one action that always asks."""

    text: str = Field(
        min_length=1, max_length=protocol.TYPE_TEXT_MAX_LENGTH,
        description="Exactly what to type before Return, up to 500 characters.",
    )


class WaitArguments(DesktopArguments):
    """`desktop.wait`: let the screen settle for between half a second and five."""

    seconds: float = Field(default=1.0, ge=0.5, le=5.0, description="How long to wait, 0.5 to 5.")


class OpenArguments(DesktopArguments):
    """`desktop.open`: start an installed program by name, or open an http(s) web page."""

    target: str = Field(
        min_length=1, max_length=200,
        description=(
            "A program's name, such as 'firefox', 'browser', 'files', 'terminal' or 'spotify',"
            " or a web address starting with https:// or http://."
        ),
    )

    @field_validator("target", mode="before")
    @classmethod
    def _squeeze(cls, value: Any) -> Any:
        return _squeezed(value)


class AskUserArguments(DesktopArguments):
    """`desktop.ask_user`: ask the user in the overlay; the answer comes back as the result."""

    question: str = Field(min_length=1, max_length=500, description="One question, as short as it can be.")

    @field_validator("question", mode="before")
    @classmethod
    def _squeeze(cls, value: Any) -> Any:
        return _squeezed(value)


class DoneArguments(ToolArguments):
    """`desktop.done`: the turn is finished, and the summary is what the person reads."""

    summary: str = Field(
        min_length=1, max_length=MAX_SUMMARY_CHARS,
        description=(
            "One or two sentences to the person, in the second person, saying what you did or"
            " found. They do not see what you see: when they asked for something, write it out."
            " If you already wrote your answer this step, that answer is the reply."
        ),
    )

    @field_validator("summary", mode="before")
    @classmethod
    def _squeeze(cls, value: Any) -> Any:
        return _squeezed(value)


@dataclass(frozen=True)
class Spec:
    """One row of 02's table: its id, the model's arguments and what it is for."""

    tool: str
    arguments: type[ToolArguments]
    description: str


DESKTOP_SPECS: tuple[Spec, ...] = (
    Spec(LOOK_TOOL, LookArguments,
         "Look at the screen now without doing anything, and get a fresh frame back."),
    Spec(ZOOM_TOOL, ZoomArguments,
         "Get a close-up of the part of the screen around a point, to read small text or tell "
         "icons apart. It changes nothing; points you give later are still on the whole screen."),
    Spec("desktop.click", ClickArguments,
         "Click one element you can see in the newest picture. Aim at its centre."),
    Spec("desktop.move", MoveArguments,
         "Move the pointer to a point in the frame without clicking, to hover."),
    Spec("desktop.drag", DragArguments,
         "Drag with the left button held from one point to another, for example to select or "
         "move something."),
    Spec("desktop.scroll", ScrollArguments,
         "Scroll the page or list under a point up, down, left or right."),
    Spec("desktop.type", TypeArguments,
         "Type text. Give the field's x and y to click it first, all in one step, and replace: true "
         "to overwrite what it holds. Write the home folder as ~, as in ~/Documents/notes.txt; never "
         "guess its full path. Never type passwords or other credentials."),
    Spec("desktop.key", KeyArguments,
         "Press one key or a keyboard combo in the focused window, such as 'ctrl+l' or 'Return'. To "
         "go to a folder or an address: ctrl+l, then desktop.type without x and y, then Return."),
    Spec("desktop.type_submit", TypeSubmitArguments,
         "Type text and press Return, with the same x, y and replace as desktop.type. The user may "
         "be asked first."),
    Spec("desktop.open", OpenArguments,
         "Start a program by its name, or open a web page by its address, in one step. Use this"
         " instead of looking for an icon or a menu whenever you need to start a program or go"
         " to a web site; 'browser' starts the user's default browser. A program you"
         " opened before in this task is brought to the front again. To search, give the search page's address with the"
         " words in it. The result's note says whether the window is in front."),
    Spec("desktop.wait", WaitArguments,
         "Wait a moment for the screen to settle, between 0.5 and 5 seconds."),
    Spec(ASK_USER_TOOL, AskUserArguments,
         "Ask the user a question in their overlay and wait for the answer."),
    Spec(DONE_TOOL, DoneArguments,
         "Finish the turn. The summary is the reply the user sees. Take each name, number and date "
         "in it from the row it belongs to, and say what you could not see or do."),
)


# -- One turn's actions ----------------------------------------------------------------------


def _words(value: Any) -> str | None:
    """A client's own words, bounded to one line — and never a picture's bytes (06 §6.5)."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = " ".join(value.split())
    if "base64," in text or text.casefold().startswith("data:"):
        return "[picture]"
    return text[:MAX_RESULT_TEXT]


def checked_frame(url: Any) -> str | None:
    """One incoming frame as a picture the model may see, or None when it is not one.

    Every frame the client sends passes through :func:`biflok.images.checked` (03 §3.5), which
    decodes it once to prove it is a bounded JPEG, PNG or WebP; a frame that fails is dropped
    rather than raised, and nothing about it is logged.
    """
    if not isinstance(url, str) or not url.strip():
        return None
    try:
        return images.checked(url)
    except ValueError:
        return None


def frame_size(url: str) -> tuple[int, int] | None:
    """The pixel size of a checked `data:` frame, or None when it cannot be read."""
    header, _, payload = url.partition(",")
    media_type = header[5:].partition(";")[0]
    try:
        return protocol.frame_pixel_size(base64.b64decode(payload), media_type)
    except (ValueError, binascii.Error):
        return None


def _fingerprint(tool: str, arguments: dict[str, Any]) -> str:
    """Name one call exactly, so the same action is recognised as the same action."""
    return json.dumps([tool, arguments], sort_keys=True, ensure_ascii=False)


def _names(options: list[tuple[str, str]]) -> str:
    return ", ".join(name for name, _ in options[:8])[:MAX_RESULT_TEXT]


def admits(reply: str) -> bool:
    """Whether a reply only says that the choice cannot be seen, and names none anyway."""
    about = [part for part in re.split(r"(?<=[.!?])\s+|\n+|;\s", reply) if CHOICE.search(part)]
    return bool(about) and all(DENIAL.search(part) for part in about)


@dataclass
class DesktopControl:
    """What one turn's run-scoped `desktop.*` tools share: the socket, the flags and the count.

    One object per turn, exactly like :class:`biflok.hive.runner.PingDecision` carries one
    run's ``notify.decide``: the tools are built around it, so what an action learned (a fresh
    frame, a decline, the summary that ends the turn) outlives the tool call itself.
    """

    session: Any                        # sessions.DesktopSession; Any keeps this importable in a test
    turn_id: str
    settings: DesktopSettings
    allow_actions: bool = True
    #: 02's action wait; the session applies it, and a test may lower it.
    timeout: float = protocol.ACTION_RESULT_TIMEOUT_SECONDS
    #: The loop's `turn.status` sender, so the overlay shows `acting` / `waiting_user`.
    notify: Status | None = None
    #: The `desktop.done` summary once the model has finished.
    summary: str | None = None
    #: Why the turn must end now (`client_timeout`, `cancelled`), set by a call that failed.
    stop: str | None = None
    #: The calls the user declined this turn, by fingerprint, so none is asked twice.
    declined: set[str] = field(default_factory=set)
    #: How many pictures were handed to the model, for the loop's own bookkeeping.
    pictures: int = 0
    #: The newest frame the model has seen, which is what its next point is on.
    current: str | None = None
    #: The loop's second look at a target on a close-up; None clicks where the model pointed.
    refine: Refine | None = None
    read: Read | None = None
    #: The loop's reading of a window that is about to be left; None keeps nothing of it.
    note: Note | None = None
    #: The loop's check of which option is marked; None believes the model.
    marks: Marks | None = None
    #: How often an answer about the chosen option was sent back.
    checks: int = 0
    #: Whether anything was scrolled this turn.
    scrolled: bool = False
    #: The options seen while looking for the marked one, and the directions that showed no new ones.
    listed: set[str] = field(default_factory=set)
    ends: set[str] = field(default_factory=set)
    #: How long a click that changed nothing gets before its result is told; 0 tells it at once.
    patience: float = 0.0
    #: Seconds spent waiting for the person, which the turn's own clock does not count.
    waited: float = 0.0
    #: How often each action ran without effect since the screen last changed. Counted per
    #: action, so waiting or trying something else in between does not hide a repeat.
    fruitless: dict[str, int] = field(default_factory=dict)
    #: Close-ups taken since the last action.
    zooms: int = 0
    #: Window switches in a row.
    switches: int = 0
    #: The program in front after the last action.
    front: str = ""
    #: The window in front, with where it is: the turn's own, then after each action.
    window: protocol.ActiveWindow | None = None
    #: How often each click ran this turn, whatever the screen did.
    clicks: dict[str, int] = field(default_factory=dict)
    #: The last action, and whether it left an address bar focused with its address selected.
    last: str = ""
    in_address: bool = False
    #: Whether F2 has just opened a file's name for typing, and how often one key ran in a row.
    renaming: bool = False
    same_key: tuple[str, int] = ("", 0)
    #: What the person asked.
    task: str = ""
    #: The screens each click led to, by the click's place.
    led_to: dict[str, list[str]] = field(default_factory=dict)
    #: Clicks in a row that only led back to one of those.
    revisits: int = 0
    #: Calls refused in a row, with nothing run between them.
    refused: int = 0
    #: Programs the model has been given a tip about in this turn.
    tipped: set[str] = field(default_factory=set)
    #: Whether one click was seen not to open a folder here. Where one click opens, a second would hit
    #: whatever is in the folder at that place.
    two_clicks: bool = False
    #: Names in a row that opened nothing.
    not_opened: int = 0
    #: How often each text was typed this turn.
    typed: dict[str, int] = field(default_factory=dict)
    #: The actions of this turn that did something, each with the screen it was done on.
    trail: list[tuple[str, str | None]] = field(default_factory=list)

    async def run(self, tool: str, arguments: ToolArguments) -> ToolOutput:
        """Run one `desktop.*` row: `done` ends the turn, `zoom` reads the newest frame and
        everything else asks the client."""
        if tool == DONE_TOOL:
            return self.done(arguments)
        if tool == ZOOM_TOOL:
            return await self.zoom(arguments)
        return await self.act(tool, arguments)

    def unanswered(self, reply: str) -> bool:
        """Whether a reply says the answer is on the screen instead of giving it."""
        return bool(ASKED.search(self.task) and POINTS_AT_SCREEN.search(reply)
                    and not CONCRETE.search(reply))

    async def unmarked(self, reply: str) -> tuple[str, str] | None:
        """What is wrong with a reply that names the chosen one of several options, or None.

        The first text is for the model and the second for the person, in case the model has no
        step left or keeps to its guess. Only a picture with several options and no mark on any
        of them counts; one with a mark leaves the reply alone. A check that failed has nothing
        for the model: the reply goes out, and says that it was not checked.
        """
        if self.marks is None or self.current is None or not self._which_asked():
            return None
        # "I can't tell" is a good answer, but not before the rest of the list was looked at.
        honest = admits(reply)
        if honest and (self.checks or self.scrolled):
            return None
        moved = await self._look_again()
        options = await self._options()
        if options is None:
            return ("", reply if honest else f"{reply} {UNCHECKED}")
        self.listed |= {name.casefold() for name, _ in options}
        if (on := await self._radio_on(options)) is not None:
            claimed = [name for name, mark in options if mark != NO_MARK]
            if claimed != [on]:
                return RADIO_ON.format(name=on), RADIO_REPLY.format(name=on)
            return (SCREEN_MOVED, reply) if moved else None
        if len(options) > 1 and all(mark == NO_MARK for _, mark in options):
            if self._files_asked():
                return None if honest else (NO_FILE_MARKED, NO_FILE)
            if not self.scrolled and (found := await self._look_through(options)) is not None:
                order, instead = found
                return order, reply if honest and instead is None else instead or CANNOT_TELL.format(
                    names=_names(options))
            names = _names(options)
            return NOT_MARKED.format(names=names), reply if honest else CANNOT_TELL.format(names=names)
        return (SCREEN_MOVED, reply) if moved else None

    async def _options(self) -> list[tuple[str, str]] | None:
        """The options in the window in front and their marks; None when they could not be read."""
        area = self._front_area()
        picture = self.current if area is None else await asyncio.to_thread(
            vision.cut, self.current, area) or self.current
        try:
            async with asyncio.timeout(MARKS_SECONDS):
                options = await self.marks(picture, self.task)
            if self._files_asked():
                return [(name, NO_MARK if mark == FOCUS_MARK else mark) for name, mark in options]
            return options
        except Exception as error:  # noqa: BLE001 - an answer that was not checked still stands
            LOGGER.info("The marked option was not looked for: %s", type(error).__name__)
            return None

    def _which_asked(self) -> bool:
        """Whether the question is which of several options is the chosen one."""
        return WHICH_CHOSEN.search(self.task) is not None and HOW_MANY.search(self.task) is None

    def _files_asked(self) -> bool:
        """Whether the question is which file is selected in the file manager in front."""
        app = self.window.app if self.window is not None else ""
        return _program(app or "").casefold() in LISTS_FILES and FILE_ASKED.search(self.task) is not None

    async def _radio_on(self, options: list[tuple[str, str]]) -> str | None:
        """The one of several radio buttons with a dot in it; None when the pixels do not settle it."""
        if (self.refine is None or not 1 < len(options) <= MAX_RADIOS
                or not any(mark == RADIO_MARK for _, mark in options)):
            return None
        area = self._front_area() or (0, 0, *self.frame_size())

        async def dot(name: str) -> float | None:
            point = await self._look(RADIO_TARGET.format(name=name), area)
            if point is None:
                return None
            return await asyncio.to_thread(
                vision.unevenness, self.current, *vision.to_pixels(*point, self.frame_size()))

        try:
            async with asyncio.timeout(REFINE_SECONDS):
                found = await asyncio.gather(*(dot(name) for name, _ in options))
        except Exception as error:  # noqa: BLE001 - what the model saw stands then
            LOGGER.info("The radio buttons were not measured: %s", type(error).__name__)
            return None
        if None in found:
            return None
        ranked = sorted(zip(found, (name for name, _ in options), strict=True), reverse=True)
        (most, on), (second, _) = ranked[:2]
        return on if most >= RADIO_DOT and most >= RADIO_TIMES * second else None

    async def _mark_in_view(self, direction: str) -> str | None:
        """What a scroll brought into the picture, while looking for the marked option."""
        options = await self._options() or []
        names = {name.casefold() for name, _ in options}
        if options and names <= self.listed:
            self.ends.add(direction)
        self.listed |= names
        marked = [option for option in options if option[1] != NO_MARK]
        if len(marked) == 1:
            return MARK_HERE.format(names=marked[0][0][:MAX_RESULT_TEXT], mark=marked[0][1])
        if marked or not options:
            return None
        if {"up", "down"} <= self.ends:
            return ALL_SEEN
        onward = {"up": "down", "down": "up"}.get(direction, direction) if direction in self.ends else direction
        return NO_MARK_HERE.format(names=_names(options), onward=onward)

    async def _look_through(self, options: list[tuple[str, str]]) -> tuple[str, str | None] | None:
        """Scroll the list to its end and back to its start until an option in it is marked.

        For a model that answered without scrolling: told to scroll, it gave up or searched for the
        word instead. The first text is for the model and the second for the person, None when no
        option is marked. None at all when the list could not be looked through.
        """
        size = self.frame_size()
        if not self.allow_actions or size is None or any(
                tool_granted(self.settings.confirm_tools, step) for step in ("desktop.scroll", MOVE_TOOL)):
            return None
        left, top, width, height = self._front_area() or (0, 0, *size)
        aside, ended = self._aside(), 0
        for turn in (5, -5):
            for _ in range(MAX_LOOK_ALONG * (1 if turn > 0 else 2)):
                steps = [("desktop.scroll", {"x": left + width // 2, "y": top + height // 2, "dx": 0, "dy": turn})]
                for step, args in [*steps, *([] if aside is None else [(MOVE_TOOL, aside)])]:
                    if self._over() or self.session.cancelled(self.turn_id):
                        return None
                    result = await self._request(step, args, None, irreversible=False)
                    if result is None or not result.ok:
                        return None
                if (picture := checked_frame(result.frame)) is None:
                    return None
                self.scrolled = True
                self.current, self.window = picture, result.active_window or self.window
                seen, options = options, await self._options()
                if not options:
                    return None
                self.listed |= {name.casefold() for name, _ in options}
                marked = [option for option in options if option[1] != NO_MARK]
                if marked:
                    name, mark = marked[0]
                    return None if len(marked) > 1 else (
                        MARK_HERE.format(names=name[:MAX_RESULT_TEXT], mark=mark), RADIO_REPLY.format(name=name))
                if [name for name, _ in options] == [name for name, _ in seen]:
                    ended += 1
                    break
        return (ALL_SEEN, None) if ended == 2 else None

    async def _look_along(self, arguments: ScrollArguments, steps: list[tuple[str, dict[str, Any]]],
                          ) -> str | None:
        """Look for the marked option after a scroll, and scroll on by itself until it is in view.

        Told to scroll on, a small model turned back or searched for the word instead. Not when the
        person is asked about every scroll: that would ask about ones the model did not make.
        """
        direction = arguments.direction
        said = await self._mark_in_view(direction)
        if any(tool_granted(self.settings.confirm_tools, step) for step, _ in steps):
            return said
        for _ in range(MAX_LOOK_ALONG):
            if (said is None or not said.startswith(NO_MARK_HERE.partition("{")[0]) or direction in self.ends
                    or self._over() or self.session.cancelled(self.turn_id)):
                break
            result = None
            for step, args in steps:
                result = await self._request(step, args, arguments, irreversible=False)
                if result is None or not result.ok:
                    return said
            if (picture := checked_frame(result.frame)) is None:
                return said
            shown = images.captured.get()
            if shown and shown[-1] == self.current:   # the model reads the list where it stands now
                shown[-1] = picture
            self.current, self.window = picture, result.active_window or self.window
            said = await self._mark_in_view(direction)
        return said

    def _aside(self) -> dict[str, int] | None:
        """A place on the title bar of the window in front, to rest the pointer on.

        Resting on an option it draws a border around it that looks like the mark of the chosen
        one, and was reported as that. None when it may not be moved, or not without asking.
        """
        area = self._front_area()
        if area is None or not self.allow_actions or tool_granted(self.settings.confirm_tools, MOVE_TOOL):
            return None
        width, height = self.frame_size()
        return {"x": min(area[0] + area[2] // 2, width - 1), "y": min(area[1] + TITLE_BAR, height - 1)}

    async def _look_again(self) -> bool:
        """Take a fresh picture, and say whether it shows something else than the last one.

        A page that loads slowly is often not in the picture of the click that opened it.
        """
        if self._over() or tool_granted(self.settings.confirm_tools, LOOK_TOOL):
            return False
        before = self.current
        aside = self._aside()
        result = await self._request(LOOK_TOOL if aside is None else MOVE_TOOL, aside or {}, None,
                                     irreversible=False)
        picture = checked_frame(result.frame) if result is not None and result.ok else None
        if picture is None:
            return False
        self.current, self.window = picture, result.active_window or self.window
        seen = await asyncio.to_thread(vision.difference, before, picture, self._front_area())
        return seen is not None and seen[0] == vision.CHANGED and seen[1]

    def reply(self, text: str) -> str:
        """What the person reads: the step's own text, or the summary when only that answers."""
        text, summary = text.strip(), self.summary or ""
        if text and ASKED.search(self.task) and CONCRETE.search(summary) and not CONCRETE.search(text):
            return summary
        return text or summary

    def done(self, arguments: ToolArguments) -> ToolOutput:
        """`desktop.done`: remember the summary that becomes the turn's reply (03 §3.5)."""
        summary = str(getattr(arguments, "summary", "") or "").strip()
        if summary:
            self.summary = summary
        return ToolOutput({"ok": True, "done": True})

    async def zoom(self, arguments: ZoomArguments) -> ToolOutput:
        """`desktop.zoom`: the newest frame again, with a close-up of one part beside it."""
        part = None if self.current is None else await asyncio.to_thread(
            vision.close_up, self.current, arguments.x, arguments.y)
        if part is None:
            return ToolOutput({"ok": False, "note": "There is no picture to zoom in on. Look first."})
        if self.zooms >= MAX_ZOOMS:
            return self._refuse(ZOOMED_ENOUGH)
        self.zooms += 1
        self.pictures += 2
        images.attach(self.current)
        images.attach(part.url)
        return ToolOutput({"ok": True, "note": (
            "The first picture is the whole screen, the second the close-up. The close-up is for "
            "reading only: give every point on the 0-1000 grid of the whole screen.")})

    def _refuse(self, note: str) -> ToolOutput:
        """Answer a call that is not run with why, and with the newest picture."""
        self.refused += 1
        if self.current is not None:
            self.pictures += 1
            images.attach(self.current)
        return ToolOutput({"ok": False, "note": note})

    def frame_size(self) -> tuple[int, int]:
        """The pixels of the frame the client maps a point from: the newest one's, else the
        size it said hello with."""
        size = frame_size(self.current) if self.current else None
        if size is not None:
            return size
        screen = getattr(getattr(self.session, "hello", None), "screen", None)
        return (getattr(screen, "frame_w", None) or protocol.FRAME_WIDTH,
                getattr(screen, "frame_h", None) or protocol.FRAME_HEIGHT)

    async def _look(self, target: str, window: tuple[int, int, int, int],
                    ) -> tuple[float, float] | None:
        """Where a target is in one window, as a grid point of the whole frame."""
        picture = await asyncio.to_thread(vision.cut, self.current, window)
        found = await self.refine(picture, target) if picture is not None else None
        if found is None:
            return None
        x, y, width, height = window
        frame_w, frame_h = self.frame_size()
        width, height = min(width, frame_w - x), min(height, frame_h - y)
        return ((x + found[0] / vision.GRID * width) / frame_w * vision.GRID,
                (y + found[1] / vision.GRID * height) / frame_h * vision.GRID)

    def _named_window(self, target: str) -> tuple[int, int, int, int] | None:
        """The window in front, when its place is known and the target names it.

        By its own title ("the OK button in the Configure window" for "Configure — Dolphin"), or
        by its program. Only the title settles it for a dialog, which can be another window.
        """
        area = self._front_area()
        if area is None:
            return None
        title = re.split(r"\s[—–-]\s", self.window.title or "")[0].strip()
        if title and re.search(rf"\b{re.escape(title)}\W+(?:window|dialog)\b", target, re.IGNORECASE):
            return area
        name = _program(self.window.app or "")
        if not name or IN_POPUP.search(target) or not re.search(rf"\b{re.escape(name)}\b", target, re.IGNORECASE):
            return None
        return area

    def _front_area(self) -> tuple[int, int, int, int] | None:
        """Where the window in front is, in frame pixels; None while the client has not said."""
        area = self.window.area if self.window is not None else None
        return None if area is None else (area.x, area.y, area.w, area.h)

    async def _close(self, target: str, point: tuple[float, float]) -> tuple[float, float] | None:
        """Where a target is on a close-up around a point; None when that does not show it.

        At the side of the close-up the labels are cut off, and a small model then takes the row
        above or below for the target. So such an answer is looked at again from the middle.
        """
        found = shown = None
        for _ in range(2):
            part = await asyncio.to_thread(vision.close_up, self.current, *point)
            if part == shown:  # at the side of the screen there is no more to show
                break
            shown = part
            seen = await self.refine(part.url, target) if part is not None else None
            if seen is None:
                break
            point = found = part.to_grid(*seen)
            if all(CLOSE_UP_EDGE <= value <= vision.GRID - CLOSE_UP_EDGE for value in seen):
                break
        return found

    async def _search(self, target: str) -> tuple[float, float] | None:
        """A target the close-up did not show, looked for in the whole window in front.

        A look at that much of the screen sometimes "sees" what is not there, so what it finds
        only counts when a close-up around it shows the target too.
        """
        area = self._front_area()
        found = await self._look(target, area) if area is not None else None
        return None if found is None else await self._close(target, found)

    def _within(self, point: tuple[float, float], window: tuple[int, int, int, int]) -> bool:
        x, y = vision.to_pixels(*point, self.frame_size())
        return (window[0] <= x < window[0] + window[2]
                and window[1] <= y < window[1] + window[3])

    async def pixels(self, x: int, y: int, target: str = "") -> dict[str, int]:
        """A grid point as frame pixels, after a second look at a close-up when it has a name.

        The first pass finds the right area and is often a few pixels beside a small target;
        pointing again on the scaled-up part is what lands on it. A second look that fails, is
        late or does not see the target leaves the first point as it was.

        A text field is looked for in the whole window at once: its label is too far from its
        middle to be on a close-up.

        A point beside the window in front is first looked for in that window: on an empty part of
        the screen the close-up "found" everything in its middle.

        A target that names the program in front is looked for in that whole window when a
        point falls beside it: a close-up around a wrong guess only shows the neighbour, and a
        small model then picks something there. One the close-up does not show at all is
        looked for in the window in front.
        """
        point: tuple[float, float] = (x, y)
        if self.refine is not None and target and self.current is not None:
            window = self._named_window(target)
            try:
                # One allowance for all the looks; what the earlier ones found is kept.
                async with asyncio.timeout(REFINE_SECONDS):
                    strayed = searched = window is not None and not self._within(point, window)
                    if strayed and (found := await self._look(target, window)) is not None:
                        point, strayed = found, False
                    if FIELD.search(target) and not IN_FIELD.search(target):
                        if not searched:
                            area = window or self._front_area() or (0, 0, *self.frame_size())
                            point = await self._look(target, area) or point
                        return self._point(point)
                    front = self._front_area()
                    if window is None and front is not None and not self._within(point, front) and not (
                            IN_POPUP.search(target)):
                        # A small model sometimes gives the place within the window as that on the screen.
                        if (found := await self._search(target)) is not None:
                            return self._point(found)
                        searched = True
                    closer = await self._close(target, point)
                    if closer is None and not searched:
                        point = await self._search(target) or point
                    elif closer is not None:
                        if window is None or strayed or self._within(closer, window):
                            point = closer
                        elif (found := await self._look(target, window)) is not None:
                            point = found
            except Exception as error:  # noqa: BLE001 - the point so far is still a point
                LOGGER.info("A desktop click kept its earlier point: %s", type(error).__name__)
        return self._point(point)

    def _point(self, point: tuple[float, float]) -> dict[str, int]:
        x, y = vision.to_pixels(*point, self.frame_size())
        return {"x": x, "y": y}

    async def act(self, tool: str, arguments: DesktopArguments) -> ToolOutput:
        """Ask the client to run one tool and keep what came back.

        The arguments the client executes are the tool's own (``why`` and ``irreversible`` are
        the server's business, 02), and the call is fingerprinted so a declined one is never
        asked again in the same words.
        """
        # A pointing tool's `target` is words for the second look; `desktop.open`'s is the program.
        ours = {"why", "irreversible"} | (set() if isinstance(arguments, OpenArguments) else {"target"})
        said = arguments.model_dump(mode="json", exclude=ours, exclude_none=True)
        fingerprint = _fingerprint(tool, said)
        if fingerprint in self.declined:
            # 02: a declined action must not be retried; the model has to choose another way.
            self.refused += 1
            return ToolOutput({"ok": False, "declined": True,
                               "note": "The user declined this action. Do not repeat it."})
        if self._over():
            return ToolOutput({"ok": False, "note": "The turn is over."})
        place = _fingerprint(tool, {
            key: value // SAME_PLACE if key in ("x", "y", "x1", "y1", "x2", "y2") else value
            for key, value in said.items()})
        if tool not in PASSIVE_TOOLS:
            self.zooms = 0
        if self.fruitless.get(place, 0) >= MAX_FRUITLESS:
            return self._refuse(STUCK_NOTE)
        if tool == "desktop.key" and str(said.get("keys", "")).replace(" ", "").lower() in SWITCH_KEYS:
            if self.switches >= MAX_SWITCHES:
                return self._refuse(SWITCH_NOTE)
            self.switches += 1
        elif tool not in NEVER_FRUITLESS or tool == "desktop.open":
            self.switches = 0
        key = str(said.get("keys", "")).replace(" ", "").lower() if tool == "desktop.key" else ""
        if (isinstance(arguments, FieldArguments) and arguments.x is not None and not arguments.target.strip()
                and self.refine is not None and not self.renaming and not self.in_address):
            return self._refuse(NAME_THE_FIELD)
        if key in WORD_SEARCH and self.marks is not None and self._which_asked():
            return self._refuse(MARKS_ARE_SEEN)
        if tool == "desktop.open" and self.not_opened >= MAX_NOT_OPENED:
            return self._refuse(NOT_INSTALLED.format(count=self.not_opened))
        if isinstance(arguments, FieldArguments):
            if self.typed.get(said["text"], 0) >= MAX_SAME_TEXT:
                return self._refuse(SAME_TEXT.format(count=MAX_SAME_TEXT))
            self.typed[said["text"]] = self.typed.get(said["text"], 0) + 1
        if await self._looped(tool, place):
            return self._refuse(LOOPED)
        if key in SINGLE_KEYS and self.same_key == (key, MAX_SAME_KEY):
            return self._refuse(SAME_KEY.format(count=MAX_SAME_KEY))
        if tool not in PASSIVE_TOOLS and tool != "desktop.wait":
            self.same_key = (key, self.same_key[1] + 1 if key and key == self.same_key[0] else 1)
        if tool == "desktop.click":
            if self.revisits >= MAX_REVISITS and place in self.led_to:
                return self._refuse(CIRCLES)
            if self.clicks.get(place, 0) >= MAX_CLICKS:
                return self._refuse(STUCK_NOTE)
            self.clicks[place] = self.clicks.get(place, 0) + 1
        self.refused = 0
        if tool not in NEVER_FRUITLESS:
            self.trail.append((place, self.current))
        await self._status("waiting_user" if tool == ASK_USER_TOOL else "acting")
        before = self.current
        leaving = asyncio.create_task(self._left(before)) if (
            tool == "desktop.open" and self.trail and self.note is not None and before is not None) else None
        try:
            return await self._act(tool, arguments, said, key, place, fingerprint, before, leaving)
        finally:
            if leaving is not None:
                leaving.cancel()

    async def _left(self, picture: str) -> str:
        """What the window in front holds that the task may need, before another one covers it."""
        area = self._front_area()
        window = picture if area is None else await asyncio.to_thread(vision.cut, picture, area) or picture
        try:
            async with asyncio.timeout(NOTE_SECONDS):
                return (await self.note(window, self.task)).strip()[:MAX_NOTE]
        except Exception as error:  # noqa: BLE001 - the program opens without it
            LOGGER.info("A window that was left was not read: %s", type(error).__name__)
            return ""

    async def _act(self, tool: str, arguments: DesktopArguments, said: dict[str, Any], key: str,
                   place: str, fingerprint: str, before: str | None,
                   leaving: asyncio.Task[str] | None) -> ToolOutput:
        """Run one action that nothing spoke against, and say what came of it."""
        result: protocol.ActionResult | None = None
        steps = await self._steps(tool, arguments, said)
        clicked = steps[0][0] == "desktop.click" if len(steps) > 1 else self.last == "desktop.click"
        inside = (isinstance(arguments, FieldArguments) and clicked and not arguments.replace
                  and ADDRESS.fullmatch(said["text"].strip()) is not None)
        for index, (step, args) in enumerate(steps):
            if index and (self._over() or self.session.cancelled(self.turn_id)):
                return ToolOutput({"ok": False, "note": "The turn is over."})
            last = index == len(steps) - 1
            result = await self._request(step, args, arguments, irreversible=last and bool(
                getattr(arguments, "irreversible", False)))
            if result is None:
                self.stop = "cancelled" if self.session.cancelled(self.turn_id) else "client_timeout"
                return ToolOutput({"ok": False, "note": "The client did not answer."})
            if not result.ok:
                break
        result = await self._after_a_pause(tool, arguments, said, before, result)
        self.frame(result.frame)
        if not result.ok and (_words(result.note) or "").casefold() == DECLINED:
            self.declined.add(fingerprint)
        data = self.outcome(result)
        if leaving is not None and result.ok and (text := await leaving):
            data["window_you_left"] = {"note": LEFT_WINDOW, "program": _program(self.front), "text": text}
        dropped = self.last == "desktop.drag"
        if tool == "desktop.open":
            self.not_opened = 0 if result.ok else self.not_opened + 1
        if tool not in PASSIVE_TOOLS:
            self.last = tool
            if tool != "desktop.wait":
                self.renaming = bool(result.ok) and key == "f2"
            self.in_address = bool(result.ok) and tool == "desktop.key" and (
                str(said.get("keys", "")).replace(" ", "").lower() in ADDRESS_KEYS)
        if inside and result.ok:
            data["hint"] = INSIDE_ADDRESS
        elif dropped and result.ok and tool == "desktop.click" and MOVE_HERE.search(
                getattr(arguments, "target", "") or ""):
            data["hint"] = MOVED
        elif dropped and result.ok and tool == "desktop.click" and COPY_HERE.search(
                getattr(arguments, "target", "") or ""):
            data["hint"] = COPIED_HERE
        elif tool == "desktop.scroll" and result.ok:
            self.scrolled = True
            looked = (await self._look_along(arguments, steps) if self.marks is not None
                      and self.current is not None and self._which_asked() else None)
            data["hint"] = looked or HOVERED
        elif result.ok and result.active_window is not None and GREETING.match(
                result.active_window.title or ""):
            data["hint"] = GREETED.format(title=_words(result.active_window.title))
        elif tool == "desktop.open" and not result.ok:
            data["hint"] = NOT_OPENED
            self.fruitless[place] = self.fruitless.get(place, 0) + 1
        elif result.ok and result.active_window is not None and not (
                isinstance(arguments, FieldArguments) and "/" in said["text"]) and (
                SAVE_DIALOG.match(result.active_window.title or "")):
            data["hint"] = SAVE_WHERE
        elif result.ok and (single := self._only_selected(arguments, result)):
            data["hint"] = single
            self.two_clicks = self.two_clicks or single == ONLY_SELECTED
        elif result.ok and tool == "desktop.click" and self.current is not None:
            area = self._judged(tool, said, result.active_window)
            for earlier in self.led_to.setdefault(place, []):
                seen = await asyncio.to_thread(vision.difference, earlier, self.current, area)
                if earlier != before and seen is not None and seen[0] == vision.UNCHANGED:
                    data["hint"] = SEEN_BEFORE
                    self.revisits += 1
                    break
            else:
                self.revisits = 0
                self.led_to[place].append(self.current)
        front = (_words(result.active_window.app) or "") if result.active_window else ""
        if front and self.front and front != self.front and tool == "desktop.click":
            data["warning"] = STRAYED.format(now=_program(front), before=_program(self.front))
        elif front and self.front and front != self.front and key in SINGLE_KEYS:
            data["warning"] = OPENED_OTHER.format(now=_program(front), before=_program(self.front))
        tip = self._tip(front, said) if result.ok else ""
        rows = await self._rows(front, said, arguments, result) if result.ok else None
        if rows is not None:
            data["list"] = {"note": ROWS_READ, **rows}
        elif tip or self._wants_rows(front, said, arguments):
            # A click for a column that is still cut off is the moment to say how to get it.
            data["tip"] = tip or PROGRAM_TIPS[_program(front).casefold()]["ctrl+3"]
        self.front = front or self.front
        if result.ok and tool != ASK_USER_TOOL and before is not None and self.current is not None:
            area = self._judged(tool, said, result.active_window)
            seen = await asyncio.to_thread(vision.difference, before, self.current, area)
            if seen is not None:
                change, inside = seen
                stuck = _stuck(change, inside)
                data["screen"] = (SCROLL_UNCHANGED if stuck and tool == "desktop.scroll"
                                  else SCREEN_NOTES[vision.UNCHANGED] if stuck
                                  else SCREEN_NOTES[change] if inside else ELSEWHERE)
                if key in COPY_KEYS:
                    data["screen"] = MOVE_NOT_COPY if MOVE_ASKED.search(self.task) else COPIED
                    stuck = False
                elif stuck and tool == "desktop.key" and result.active_window is not None and (
                        title := _words(result.active_window.title)):
                    data["screen"] += KEYS_GO_TO.format(title=title)
                if not stuck:
                    if inside:
                        self.fruitless.clear()
                elif tool not in NEVER_FRUITLESS:
                    self.fruitless[place] = self.fruitless.get(place, 0) + 1
        self.window = result.active_window or self.window
        return ToolOutput(data)

    def _meant(self, arguments: ClickArguments) -> dict[str, Any]:
        """What a plain click in a file list leaves out of what its own reason says it is for."""
        program = _program((self.window.app if self.window is not None else "") or "").casefold()
        if (program not in LISTS_FILES or arguments.ctrl or arguments.count != 1 or arguments.button != "left"
                or IN_POPUP.search(arguments.target or "")):
            return {}
        why = f"{arguments.target or ''} {arguments.why or ''}"
        if self.two_clicks and FOLDER.search(arguments.target or "") and OPENS.search(why) and not SIDEBAR.search(why):
            return {"count": 2}
        if self.last == "desktop.click" and SEVERAL_ASKED.search(self.task) and ADDS.search(why):
            return {"ctrl": True}
        return {}

    def _only_selected(self, arguments: Any, result: protocol.ActionResult) -> str | None:
        """What a plain click in a file list did not do, when the folder shown is still the same."""
        now = result.active_window
        if (not isinstance(arguments, ClickArguments) or arguments.ctrl or arguments.count != 1
                or self._meant(arguments) or arguments.button != "left" or now is None or self.window is None
                or now.title != self.window.title or _program(now.app or "").casefold() not in LISTS_FILES):
            return None
        if FOLDER.search(arguments.target or ""):
            return ONLY_SELECTED
        return ONE_SELECTED if SEVERAL_ASKED.search(self.task) else None

    async def _looped(self, tool: str, place: str) -> bool:
        """Whether this action begins the same round a third time, on the screen it began on before.

        Each step of such a round changes the screen, so none of them looks stuck. Paging through
        something repeats its steps too, but on another screen every time.
        """
        if tool in NEVER_FRUITLESS or self.current is None:
            return False
        for length in range(2, MAX_ROUND + 1):
            last, earlier = self.trail[-length:], self.trail[-2 * length:-length]
            if (len(earlier) < length or [step for step, _ in last] != [step for step, _ in earlier]
                    or last[0][0] != place or len({step for step, _ in last}) < 2):
                continue
            area = self._front_area()
            seen = await asyncio.to_thread(vision.difference, last[0][1], self.current, area) if (
                last[0][1] is not None) else None
            if seen is not None and (seen[0] != vision.CHANGED or not seen[1]):
                return True
        return False

    async def _after_a_pause(self, tool: str, arguments: Any, said: dict[str, Any],
                             before: str | None, result: protocol.ActionResult,
                             ) -> protocol.ActionResult:
        """A click that seems to have done nothing, looked at again a moment later.

        A busy program handles a click late. Told that nothing changed, the model clicks again,
        and the second click closes the menu the first one was about to open.
        """
        after = checked_frame(result.frame)
        if (not self.patience or tool != "desktop.click" or not result.ok or before is None or after is None
                or tool_granted(self.settings.confirm_tools, "desktop.wait") or self._over()
                or self.session.cancelled(self.turn_id)):
            return result
        seen = await asyncio.to_thread(
            vision.difference, before, after, self._judged(tool, said, result.active_window))
        if seen is None or not _stuck(*seen):
            return result
        later = await self._request("desktop.wait", {"seconds": self.patience}, arguments,
                                    irreversible=False)
        # The click itself ran; a wait that failed only means there is no later picture.
        return later if later is not None and later.ok else result

    def _tip(self, front: str, said: dict[str, Any]) -> str:
        """What to know about the program in front, when it matters and not with every result."""
        name = front.casefold().rsplit(".", 1)[-1]
        tips = PROGRAM_TIPS.get(name, {})
        key = str(said.get("keys", "")).replace(" ", "").lower()
        if not key or key not in tips:
            key = ""
            if name in self.tipped:
                return ""
        self.tipped.add(name)
        return tips.get(key, "")

    @staticmethod
    def _wants_rows(front: str, said: dict[str, Any], arguments: Any) -> bool:
        """Whether this action was one that shows a file list or its columns."""
        keys = str(said.get("keys", "")).replace(" ", "").lower()
        target = str(getattr(arguments, "target", "") or "")
        return _program(front).casefold() in LISTS_FILES and (
            keys in LIST_KEYS or LIST_CLICK.search(target) is not None)

    async def _rows(self, front: str, said: dict[str, Any], arguments: Any,
                    result: protocol.ActionResult) -> dict[str, Any] | None:
        """The file list now in the picture as text, or None when no full row can be read.

        A list whose date column is cut off has no full rows, so the model gets the tip that
        says how to make room instead.
        """
        if (self.read is None or self.current is None
                or not self._wants_rows(front, said, arguments)):
            return None
        area = result.active_window.area if result.active_window else None
        picture = self.current if area is None else await asyncio.to_thread(
            vision.cut, self.current, (area.x, area.y, area.w, area.h)) or self.current
        try:
            async with asyncio.timeout(READ_SECONDS):
                lines = await self.read(picture)
        except Exception as error:  # noqa: BLE001 - the picture still shows the list
            LOGGER.info("A desktop file list was not read: %s", type(error).__name__)
            return None
        return file_rows(lines)

    def _judged(self, tool: str, said: dict[str, Any], now: protocol.ActiveWindow | None,
                ) -> tuple[int, int, int, int] | None:
        """The window an action's effect must show in, or None for the whole screen.

        Only when the same window was in front before and after, and the action was for it: a
        click beside it or a Meta shortcut works on something else.
        """
        if now is None or now.area is None or now != self.window or tool in (
                "desktop.open", "desktop.drag"):
            return None
        if "meta" in str(said.get("keys", "")).lower() or "super" in str(said.get("keys", "")).lower():
            return None
        area = now.area
        if "x" in said and "y" in said:
            x, y = vision.to_pixels(said["x"], said["y"], self.frame_size())
            if not (area.x <= x < area.x + area.w and area.y <= y < area.y + area.h):
                return None
        return area.x, area.y, area.w, area.h

    def _over(self) -> bool:
        return self.stop is not None or getattr(self.session, "closed", False)

    async def _steps(self, tool: str, arguments: Any, said: dict[str, Any],
                     ) -> list[tuple[str, dict[str, Any]]]:
        """The client actions one call stands for, with every point in frame pixels."""
        if isinstance(arguments, (ClickArguments, MoveArguments)):
            if isinstance(arguments, ClickArguments):
                said = {**said, **self._meant(arguments)}
            if not said.get("ctrl"):
                said = {key: value for key, value in said.items() if key != "ctrl"}
            return [(tool, {**said, **await self.pixels(arguments.x, arguments.y, arguments.target)})]
        if isinstance(arguments, ScrollArguments):
            scroll = (tool, {**await self.pixels(arguments.x, arguments.y), **arguments.steps()})
            aside = self._aside() if self._which_asked() else None
            return [scroll] if aside is None else [scroll, (MOVE_TOOL, aside)]
        if isinstance(arguments, DragArguments):
            size = self.frame_size()
            x1, y1 = vision.to_pixels(arguments.x1, arguments.y1, size)
            x2, y2 = vision.to_pixels(arguments.x2, arguments.y2, size)
            return [(tool, {"x1": x1, "y1": y1, "x2": x2, "y2": y2})]
        if isinstance(arguments, FieldArguments):
            steps: list[tuple[str, dict[str, Any]]] = []
            # After ctrl+l the whole address is selected; a click would only undo that.
            # After F2 the name is open for typing; a click would close it again.
            selected = self.renaming or (
                self.in_address and ADDRESS.fullmatch(said["text"].strip()) is not None)
            if arguments.x is not None and arguments.y is not None and not selected:
                point = await self.pixels(arguments.x, arguments.y, arguments.target)
                steps.append(("desktop.click", {**point, "button": "left", "count": 1}))
            # F2 selects the name without its ending; a whole name replaces both.
            program = _program((self.window.app if self.window is not None else "") or "").casefold()
            # A cell is typed over as it is; ctrl+a would select the whole sheet.
            cell = program in SHEETS and not re.search(r"\b(?:field|box|bar)\b", arguments.target, re.IGNORECASE)
            if (arguments.replace and not cell) or (self.renaming and "." in said["text"]):
                steps.append(("desktop.key", {"keys": "ctrl+a"}))
            text = said["text"]
            if PROGRAM_TIPS.get(program) is _BROWSER and (local := LOCAL_ADDRESS.fullmatch(text.strip())):
                text = f"file://~/{local[1]}"
            return [*steps, (tool, {"text": text})]
        return [(tool, said)]

    async def _request(self, tool: str, args: dict[str, Any], arguments: Any, *,
                       irreversible: bool) -> protocol.ActionResult | None:
        """One `action.request`, asked about first when the owner or the model wants that."""
        # 02 and 06 §6.4: the owner's confirm list, or the model's own `irreversible`. The list
        # holds exact tool names; `desktop.*` there asks about every action, which is the safe
        # direction to be generous in.
        needs_confirmation = tool_granted(self.settings.confirm_tools, tool) or irreversible
        started = monotonic()
        result = await self.session.request_action(
            turn_id=self.turn_id, action_id=str(uuid4()), tool=tool, args=args,
            why=getattr(arguments, "why", None)
            or (getattr(arguments, "target", "") or "")[:WHY_MAX_CHARS] or None,
            needs_confirmation=needs_confirmation, timeout=self.timeout,
        )
        if needs_confirmation or tool == ASK_USER_TOOL:
            self.waited += monotonic() - started
        return result

    @staticmethod
    def outcome(result: protocol.ActionResult) -> dict[str, Any]:
        """One `action.result` as the model reads it: bounded words and the window it is in."""
        data: dict[str, Any] = {"ok": bool(result.ok)}
        if (error := _words(result.error)) is not None:
            data["error"] = error
        if (note := _words(result.note)) is not None:
            data["note"] = note
        if result.active_window is not None:
            data["active_window"] = {"app": _words(result.active_window.app) or "",
                                     "title": _words(result.active_window.title) or ""}
        return data

    def frame(self, url: Any) -> None:
        """Hand the client's fresh frame to the model, checked first (03 §3.5, 06 §6.5)."""
        picture = checked_frame(url)
        if picture is None:
            return
        self.pictures += 1
        self.current = picture
        images.attach(picture)

    async def _status(self, state: str) -> None:
        """Say what the turn is doing now; a socket that has gone takes no message."""
        if self.notify is None:
            return
        try:
            await self.notify(state)
        except Exception:  # noqa: BLE001 - a status the client missed is not a failure
            LOGGER.debug("A desktop turn could not say it was %s", state)


def _stuck(change: str, inside: bool) -> bool:
    """Whether an action did nothing: little moved and none of it in the window, which is a
    clock or another program."""
    return change == vision.UNCHANGED or (change == vision.DETAIL and not inside)


def _row_date(row: str) -> tuple[int, ...] | None:
    """When a row was modified, to sort by: `24/11/2026 at 06.21` or `2026-11-24 06:21`."""
    found = ROW_DATE.search(row.rpartition("|")[2])
    if found is None:
        return None
    first, month, last, hour, minute = (int(part) for part in found.groups())
    year, day = (first, last) if first > 31 else (last, first)
    if month > 12:   # 11/24/2026
        month, day = day, month
    return (year, month, day, hour, minute)


def _row_size(row: str) -> float | None:
    """A file row's size in bytes: `1,9 MiB` or `186.5 KiB`."""
    found = re.search(r"([\d.,\s]+)([BKMGTb])", row.split("|")[-2])
    number = re.sub(r"\s", "", found[1]).replace(",", ".") if found else ""
    whole, _, part = number.rpartition(".")
    try:
        value = float(f"{whole.replace('.', '')}.{part}" if whole else number)
    except ValueError:
        return None
    return value * 1024 ** "BKMGT".index(found[2].upper())


def file_rows(lines: list[str]) -> dict[str, Any] | None:
    """`name | size | modified` rows, files apart from folders; None when none is complete.

    Which one is the newest or the largest is worked out here: a small model reads the rows well
    and compares them badly, even when they are sorted.
    """
    rows: dict[str, list[str]] = {"files": [], "folders": []}
    for line in lines[:MAX_ROWS]:
        cells = [" ".join(cell.split()) for cell in line.strip().strip("|").split("|")]
        if len(cells) != 3 or not cells[0] or not any(sign.isdigit() for sign in cells[2]):
            continue
        kind = ("files" if FILE_SIZE.fullmatch(cells[1])
                else "folders" if FOLDER_SIZE.fullmatch(cells[1]) else None)
        if kind is not None:
            rows[kind].append(" | ".join(cells)[:MAX_RESULT_TEXT])
    if not any(rows.values()):
        return None
    ends: dict[str, str] = {}
    for kind, found, value, high, low in (
        ("file", rows["files"], _row_date, "newest", "oldest"),
        ("file", rows["files"], _row_size, "largest", "smallest"),
        ("folder", rows["folders"], _row_date, "newest", "oldest"),
    ):
        values = {row: value(row) for row in found}
        if len(values) > 1 and None not in values.values():
            ends[f"{high}_{kind}"] = max(values, key=values.__getitem__)
            ends[f"{low}_{kind}"] = min(values, key=values.__getitem__)
    return {**ends, **rows}


def _program(app: str) -> str:
    """A window class as the name `desktop.open` takes: `org.kde.dolphin` is `dolphin`."""
    return app.rsplit(".", 1)[-1]


def desktop_tools(control: DesktopControl, *, allow_actions: bool | None = None) -> list[Tool]:
    """The `desktop.*` tools one turn offers, bound to ``control``.

    With actions switched off (``allow_actions:false``, 06 §6.1) the turn still looks, zooms and
    still asks, and may do nothing else.
    """
    allowed = control.allow_actions if allow_actions is None else allow_actions

    def build(spec: Spec) -> Tool:
        async def handler(arguments: ToolArguments, _tool: str = spec.tool) -> ToolOutput:
            return await control.run(_tool, arguments)

        return Tool(
            spec.tool, spec.description, spec.arguments, handler, "read",
            target_field=None, confirmation=False, timeout=control.timeout * (MAX_CLIENT_ACTIONS if issubclass(spec.arguments, FieldArguments)
                                       else 1) + REFINE_SECONDS + RESULT_GRACE_SECONDS,
        )

    return [build(spec) for spec in DESKTOP_SPECS if allowed or spec.tool in PASSIVE_TOOLS]


def server_read_tools(
    available: Registry, *, grants: Iterable[str] | None, allowed: Iterable[str] | None,
    writes: bool = False,
) -> list[Tool]:
    """The server-side tools a desktop turn may call (03 §3.5).

    The intersection of what the bee is granted and what the owner allowed in
    ``desktop.allowed_server_tools``. Both sides may name a tool exactly or as ``prefix.*``.
    A write tool is offered only when the owner switched on ``allow_server_writes``; the tool
    policy still decides each call, and one that needs a confirmation is refused. The
    allowlist is empty until an owner fills it in.
    """
    allowlist = [str(name).strip() for name in (allowed or ()) if str(name).strip()]
    if not allowlist:
        return []
    return [
        tool for tool in available.tools.values()
        if (tool.access == "read" or (writes and tool.access == "write"))
        and tool_granted(grants, tool.id)
        and tool_granted(allowlist, tool.id)
    ]


__all__ = [
    "ASK_USER_TOOL",
    "AskUserArguments",
    "ClickArguments",
    "DECLINED",
    "DESKTOP_SPECS",
    "DONE_TOOL",
    "DesktopArguments",
    "DesktopControl",
    "DoneArguments",
    "DragArguments",
    "KeyArguments",
    "LOOK_TOOL",
    "LookArguments",
    "MAX_RESULT_TEXT",
    "MAX_SUMMARY_CHARS",
    "MoveArguments",
    "PASSIVE_TOOLS",
    "RESULT_GRACE_SECONDS",
    "ScrollArguments",
    "Spec",
    "TypeArguments",
    "TypeSubmitArguments",
    "SERVER_TOOLS",
    "WaitArguments",
    "ZOOM_TOOL",
    "ZoomArguments",
    "checked_frame",
    "desktop_tools",
    "frame_size",
    "server_read_tools",
]
