"""The Desktop Bee's Qt widgets: tray, overlay and the inline confirm card (04 §4.5).

One module per part of 04 §4.5, each a self-contained widget that talks to the rest of the app
through Qt signals and a handful of plain methods:

============================  ===============================================================
`tray.Tray`                   the `QSystemTrayIcon`: its five icon states, the menu and its
                              signals, and a tooltip with the mode and the last note's time.
`overlay.Overlay`             the frameless 380×520 chat window: header, transcript, current
                              action line, STOP and the input box.
`confirm.ConfirmCard`         the inline card in the overlay that asks Allow/Deny.
============================  ===============================================================

Nothing in this package imports `biflok_desktop_bee.controller`; the controller reaches these
widgets through the small protocols it defines (`View`, `TrayLike`, `Confirmer`), so the whole
controller is testable with a recording double and no Qt at all. `confirm` and `overlay` do import
the controller's `ActionPrompt`/`ControllerState` value types, which are plain dataclasses (they
carry no Qt), because those are the shape the widgets display.
"""
