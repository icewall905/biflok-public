// Desktop Bee — KWin 6 helper script (04 §4.2.4, ticket DB-14).
//
// Loaded from the data directory by `platform/kwin_helper.py` over
// org.kde.KWin /Scripting (`loadScript(path, "biflok-desktop-bee")` then `start`);
// it is not a KWin package and is not installed under ~/.local/share/kwin/scripts.
//
// It does three things:
//
//  * marks the overlay window — resourceClass `org.biflok.desktopbee`, caption starting with
//    "Desktop Bee" — keep-above, skip-taskbar, skip-switcher and on-all-desktops, and reports
//    where it is whenever its frame geometry changes;
//  * reports the focused window, so the app can hide private windows (06 §6.3);
//  * while Desktop Bee drives, moves the overlay off a menu or dialog that opens under it (the
//    overlay is masked out of the pictures, so the model would never see that menu), and puts
//    it back when the turn is over.
//
// Both reports go back into the app over D-Bus:
//
//     ActiveWindow(caption: s, resourceClass: s, pid: i)
//     ActiveGeometry(x: i, y: i, w: i, h: i)
//     OverlayGeometry(x: i, y: i, w: i, h: i, output: s)
//
// Reload safety. KWin's scripting API has no unload callback, so this script must be safe to
// run twice in the same script engine and must not leave handlers behind:
//
//  1. every handler it connects is recorded in `desktopBeeHelper.connections`, and
//     `desktopBeeCleanup()` disconnects them all — called before anything is connected, so a
//     second run replaces the first run's handlers instead of doubling them;
//  2. the window properties it sets are fixed values, so applying them twice changes nothing
//     (that is why the app can unload a stale copy, load a fresh one and lose nothing);
//  3. `desktopBeeCleanup()` is also the documented teardown entry point: when KWin unloads the
//     script it destroys the engine and every connection with it.
//
// Nothing here reads window content: captions and class names are the only things that leave
// the compositor, and they are exactly what 06 §6.3 needs.

var DESKTOP_BEE_SERVICE = "org.biflok.DesktopBee";
var DESKTOP_BEE_PATH = "/Helper";
var DESKTOP_BEE_INTERFACE = "org.biflok.DesktopBee.Helper";
var DESKTOP_BEE_OVERLAY_CLASS = "org.biflok.desktopbee";
var DESKTOP_BEE_CAPTION_PREFIX = "Desktop Bee";
var DESKTOP_BEE_DRIVING_CAPTION = "Desktop Bee — driving"; // `DRIVING_TITLE` in ui/overlay.py

// The state of this script in the running engine. On a re-run the previous object survives (a
// `var` is not reset by re-declaration), so the old connections can be dropped first.
var desktopBeeHelper = (typeof desktopBeeHelper === "object" && desktopBeeHelper !== null)
    ? desktopBeeHelper
    : { connections: [], windows: [], position: null, active: null, aside: null };

// Where the user last left the overlay, written into this file by the app when it loads the
// script (`kwin_helper.script_with_position`); null on a first start. A Wayland client cannot
// place its own window, so the compositor side puts it back.
if (typeof DESKTOP_BEE_SAVED_POSITION === "undefined") {
    var DESKTOP_BEE_SAVED_POSITION = null;
}
if (!desktopBeeHelper.position && DESKTOP_BEE_SAVED_POSITION) {
    desktopBeeHelper.position = DESKTOP_BEE_SAVED_POSITION;
}

// -- D-Bus -----------------------------------------------------------------------------------

function desktopBeeCall(method) {
    var args = [DESKTOP_BEE_SERVICE, DESKTOP_BEE_PATH, DESKTOP_BEE_INTERFACE, method];
    for (var index = 1; index < arguments.length; index = index + 1) {
        args.push(arguments[index]);
    }
    callDBus.apply(null, args);
}

function desktopBeeReportGeometry(window) {
    var rect = window.frameGeometry;
    desktopBeeHelper.position = { x: Math.round(rect.x), y: Math.round(rect.y) };
    var output = (window.output && window.output.name) ? String(window.output.name) : "";
    desktopBeeCall(
        "OverlayGeometry",
        Math.round(rect.x),
        Math.round(rect.y),
        Math.round(rect.width),
        Math.round(rect.height),
        output
    );
}

function desktopBeeReportActiveGeometry(window) {
    var rect = window.frameGeometry;
    desktopBeeCall("ActiveGeometry", Math.round(rect.x), Math.round(rect.y),
                   Math.round(rect.width), Math.round(rect.height));
}

// Follow the focused window while it moves or resizes; only one window is followed at a time.
function desktopBeeFollow(window) {
    var active = desktopBeeHelper.active;
    if (active) {
        try {
            active.signal.disconnect(active.handler);
        } catch (error) {
            // The window is gone, and its connection with it.
        }
    }
    desktopBeeHelper.active = null;
    if (window) {
        var handler = function () {
            desktopBeeReportActiveGeometry(window);
        };
        window.frameGeometryChanged.connect(handler);
        desktopBeeHelper.active = { signal: window.frameGeometryChanged, handler: handler };
        desktopBeeReportActiveGeometry(window);
    }
}

function desktopBeeReportActiveWindow(window) {
    if (!window) {
        return; // the desktop itself has the focus; nothing to report
    }
    desktopBeeFollow(window);
    desktopBeeCall(
        "ActiveWindow",
        String(window.caption || ""),
        String(window.resourceClass || ""),
        window.pid || 0
    );
}

// -- Connections -----------------------------------------------------------------------------

function desktopBeeConnect(signal, handler) {
    signal.connect(handler);
    desktopBeeHelper.connections.push({ signal: signal, handler: handler });
}

function desktopBeeCleanup() {
    for (var index = 0; index < desktopBeeHelper.connections.length; index = index + 1) {
        var connection = desktopBeeHelper.connections[index];
        try {
            connection.signal.disconnect(connection.handler);
        } catch (error) {
            // Already gone: KWin dropped the window or is unloading the whole engine.
        }
    }
    desktopBeeFollow(null);
    desktopBeeHelper.connections = [];
    desktopBeeHelper.windows = [];
}

// -- The overlay window ----------------------------------------------------------------------

function desktopBeeIsOverlay(window) {
    if (!window || !window.resourceClass) {
        return false;
    }
    if (String(window.resourceClass).toLowerCase() !== DESKTOP_BEE_OVERLAY_CLASS) {
        return false;
    }
    return String(window.caption || "").indexOf(DESKTOP_BEE_CAPTION_PREFIX) === 0;
}

// Put a newly mapped overlay where the user last left it, kept inside the usable area.
function desktopBeePlace(window) {
    var position = desktopBeeHelper.position;
    if (!position) {
        return;
    }
    try {
        var rect = window.frameGeometry;
        var area = workspace.clientArea(KWin.MaximizeArea, window);
        var x = Math.max(area.x, Math.min(position.x, area.x + area.width - rect.width));
        var y = Math.max(area.y, Math.min(position.y, area.y + area.height - rect.height));
        window.frameGeometry = { x: x, y: y, width: rect.width, height: rect.height };
    } catch (error) {
        // Placement is a convenience; the overlay stays wherever KWin put it.
    }
}

// -- Stepping aside --------------------------------------------------------------------------

function desktopBeeOverlap(a, b) {
    var width = Math.min(a.x + a.width, b.x + b.width) - Math.max(a.x, b.x);
    var height = Math.min(a.y + a.height, b.y + b.height) - Math.max(a.y, b.y);
    return width > 0 && height > 0 ? width * height : 0;
}

// Qt puts the app's name after the title ("… — driving — Desktop Bee"), so only the start counts.
function desktopBeeIsDriving(overlay) {
    return String(overlay.caption || "").indexOf(DESKTOP_BEE_DRIVING_CAPTION) === 0;
}

function desktopBeeIsPopup(window) {
    return !!window && !window.deleted && !window.minimized
        && !!(window.popupWindow || window.transient || window.dialog)
        && String(window.resourceClass || "").toLowerCase() !== DESKTOP_BEE_OVERLAY_CLASS
        && !desktopBeeIsOverlay(window.transientFor);
}

// The place that hides least of the open menus and dialogs, then least of the focused window,
// then is nearest. Every candidate lies against the edge of the screen or of a menu or dialog.
function desktopBeeFreePlace(rect, area, popups, active) {
    var xs = [rect.x, area.x, area.x + area.width - rect.width];
    var ys = [rect.y, area.y, area.y + area.height - rect.height];
    for (var index = 0; index < popups.length; index = index + 1) {
        xs.push(popups[index].x - rect.width, popups[index].x + popups[index].width);
        ys.push(popups[index].y - rect.height, popups[index].y + popups[index].height);
    }
    var best = null;
    for (var i = 0; i < xs.length; i = i + 1) {
        for (var j = 0; j < ys.length; j = j + 1) {
            if (xs[i] < area.x || xs[i] + rect.width > area.x + area.width
                || ys[j] < area.y || ys[j] + rect.height > area.y + area.height) {
                continue;
            }
            var place = { x: xs[i], y: ys[j], width: rect.width, height: rect.height };
            var hidden = 0;
            for (var k = 0; k < popups.length; k = k + 1) {
                hidden = hidden + desktopBeeOverlap(place, popups[k]);
            }
            var score = [hidden, active ? desktopBeeOverlap(place, active) : 0,
                         Math.abs(place.x - rect.x) + Math.abs(place.y - rect.y)];
            if (!best || score[0] < best.score[0]
                || (score[0] === best.score[0] && (score[1] < best.score[1]
                    || (score[1] === best.score[1] && score[2] < best.score[2])))) {
                best = { place: place, score: score };
            }
        }
    }
    return best ? best.place : null;
}

function desktopBeeStepAside(popup) {
    if (!desktopBeeIsPopup(popup)) {
        return;
    }
    var all = workspace.windowList ? workspace.windowList() : (workspace.stackingOrder || []);
    var popups = [popup.frameGeometry];
    for (var index = 0; index < all.length; index = index + 1) {
        if (all[index] !== popup && desktopBeeIsPopup(all[index])
            && all[index].isOnCurrentDesktop !== false) {
            popups.push(all[index].frameGeometry);
        }
    }
    for (var each = 0; each < desktopBeeHelper.windows.length; each = each + 1) {
        var overlay = desktopBeeHelper.windows[each];
        if (!overlay || overlay.deleted
            || !desktopBeeIsDriving(overlay)
            || !desktopBeeOverlap(overlay.frameGeometry, popup.frameGeometry)) {
            continue;
        }
        var rect = overlay.frameGeometry;
        var focused = workspace.activeWindow;
        var place = desktopBeeFreePlace(rect, workspace.clientArea(KWin.MaximizeArea, overlay),
                                        popups, focused ? focused.frameGeometry : null);
        if (!place || (place.x === rect.x && place.y === rect.y)) {
            continue;
        }
        var home = desktopBeeHelper.aside ? desktopBeeHelper.aside.home : { x: rect.x, y: rect.y };
        desktopBeeHelper.aside = { home: home, x: place.x, y: place.y };
        overlay.frameGeometry = place;
    }
}

// The turn is over: back to where the person had it, unless they moved it meanwhile.
function desktopBeeStepBack(overlay) {
    var aside = desktopBeeHelper.aside;
    if (!aside || desktopBeeIsDriving(overlay)) {
        return;
    }
    desktopBeeHelper.aside = null;
    var rect = overlay.frameGeometry;
    if (rect.x === aside.x && rect.y === aside.y) {
        overlay.frameGeometry = {
            x: aside.home.x, y: aside.home.y, width: rect.width, height: rect.height
        };
    }
}

function desktopBeeTrack(window) {
    if (desktopBeeHelper.windows.indexOf(window) === -1) {
        desktopBeeHelper.windows.push(window);
        desktopBeePlace(window);
        desktopBeeConnect(window.frameGeometryChanged, function () {
            desktopBeeReportGeometry(window);
        });
        if (window.captionChanged) {
            desktopBeeConnect(window.captionChanged, function () {
                desktopBeeStepBack(window);
            });
        }
    }
    window.keepAbove = true;
    window.skipTaskbar = true;
    window.skipSwitcher = true;
    window.onAllDesktops = true;
    desktopBeeReportGeometry(window);
}

function desktopBeeWindowAdded(window) {
    if (desktopBeeIsOverlay(window)) {
        desktopBeeTrack(window);
    } else {
        desktopBeeStepAside(window);
    }
}

// -- Start -----------------------------------------------------------------------------------

function desktopBeeStart() {
    desktopBeeCleanup(); // a re-run must not keep the previous run's handlers
    desktopBeeConnect(workspace.windowAdded, desktopBeeWindowAdded);
    desktopBeeConnect(workspace.windowActivated, desktopBeeReportActiveWindow);

    // Windows that were already there when the script was loaded (the overlay usually is).
    // KWin 6 has no `workspace.windows`; without this list the overlay was never kept above.
    var windows = workspace.windowList ? workspace.windowList() : (workspace.stackingOrder || []);
    for (var index = 0; index < windows.length; index = index + 1) {
        desktopBeeWindowAdded(windows[index]);
    }

    // And whatever has the focus now, so the blocklist is right from the first moment.
    desktopBeeReportActiveWindow(workspace.activeWindow);
}

desktopBeeStart();
