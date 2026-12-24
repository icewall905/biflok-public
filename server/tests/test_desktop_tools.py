"""DB-08: the `desktop.*` tool pack — the table, the confirmations and who may not see it.

02-protocol.md's tool table is the contract. These tests drive the run-scoped tools the way
`desktop/loop.py` does — one handler per row, one `action.request` on the session per call —
with a fake session standing in for DB-07's `DesktopSession`, so no socket and no database is
needed. The last group proves the other half of 03 §3.2: none of these tools exists in the
household tool registry, the Hive action registry or MCP's `tools/list`, so chat, voice, an
automation or an MCP client can never move the mouse.

`runner.available_registry` builds the household catalogue from the module defaults, so the
absence test needs no database either: it is the registry a household turn really binds.
"""

import asyncio
import base64
import io
import secrets
import unittest
from types import SimpleNamespace

import httpx
from PIL import Image, ImageDraw
from pydantic import ValidationError

from biflok import images
from biflok.bridge import BridgeCache
from biflok.config import Backend, Settings
from biflok.conversation import Turn
from biflok.desktop import protocol, tools, vision
from biflok.desktop.settings import DesktopSettings
from biflok.hive import actions as hive_actions
from biflok.hive import runner
from biflok.identity import Principal
from biflok.mcp_server import McpToken, _tool_definitions
from biflok.tools.policy import Approvals
from biflok.tools.registry import Registry, Tool, ToolArguments, ToolOutput

#: A 2×2 PNG: a frame both the protocol and `images.checked` accept.
FRAME = ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAC0lE"
         "QVR4nGNgQAYAAA4AAamRc7EAAAAASUVORK5CYII=")
TURN = "turn-1"


# -- The session seam ------------------------------------------------------------------------


class FakeSession:
    """The session seam one desktop tool talks to (DB-07's `sessions.DesktopSession`).

    `answers` holds one entry per action: a callable that builds the `action.result` from the
    request, or None for a client that never answers. The session keeps what it was asked, so
    a test can read the requests the way the client would.
    """

    def __init__(self, answers=(), *, cancelled: bool = False, closed: bool = False):
        self.answers = list(answers)
        self.asked: list[protocol.ActionRequest] = []
        self.timeouts: list[float] = []
        self.sent = []
        self.cancelled_flag = cancelled
        self.closed = closed
        self.person_key = "dana"

    async def send(self, message) -> None:
        self.sent.append(message)

    def cancelled(self, turn_id: str) -> bool:
        return self.cancelled_flag

    async def request_action(self, *, turn_id: str, action_id: str, tool: str, args: dict,
                             why: str | None = None, needs_confirmation: bool = False,
                             timeout: float = protocol.ACTION_RESULT_TIMEOUT_SECONDS):
        request = protocol.ActionRequest(
            id=action_id, re=turn_id, tool=tool, args=args, why=why,
            needs_confirmation=needs_confirmation,
        )
        self.asked.append(request)
        self.timeouts.append(timeout)
        answer = self.answers.pop(0) if self.answers else None
        return answer(request) if callable(answer) else answer


def accepted(frame: str = FRAME, active_window: protocol.ActiveWindow | None = None):
    """A client that ran the action and sent the screen back."""

    def answer(request: protocol.ActionRequest) -> protocol.ActionResult:
        return protocol.ActionResult(re=request.id, ok=True, frame=frame,
                                     active_window=active_window)

    return answer


def declined(request: protocol.ActionRequest) -> protocol.ActionResult:
    """A client the user clicked "No" on (02: `ok:false`, note "user declined")."""
    return protocol.ActionResult(re=request.id, ok=False, note="user declined", frame=FRAME)


def answered(**fields):
    """A client whose answer is these fields on top of a plain success."""

    def answer(request: protocol.ActionRequest) -> protocol.ActionResult:
        return protocol.ActionResult(re=request.id, frame=FRAME, **{"ok": True, **fields})

    return answer


def control(session: FakeSession | None = None, *, settings: DesktopSettings | None = None,
            allow_actions: bool = True, notify=None,
            timeout: float = protocol.ACTION_RESULT_TIMEOUT_SECONDS) -> tools.DesktopControl:
    return tools.DesktopControl(
        session=session if session is not None else FakeSession(), turn_id=TURN,
        settings=settings if settings is not None else DesktopSettings(),
        allow_actions=allow_actions, notify=notify, timeout=timeout,
    )


def handler_for(shell: tools.DesktopControl, tool_id: str):
    """One run-scoped tool of this turn, by the id the model calls it with."""
    return next(tool for tool in tools.desktop_tools(shell) if tool.id == tool_id).handler


# -- 02's table ------------------------------------------------------------------------------


class DesktopToolTableTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_pack_is_exactly_the_twelve_rows_of_the_protocol_table(self):
        # `desktop.zoom` is answered on the server, so the wire's table does not have it.
        self.assertEqual({spec.tool for spec in tools.DESKTOP_SPECS} - tools.SERVER_TOOLS,
                         set(protocol.DESKTOP_TOOLS))
        self.assertEqual(len(tools.DESKTOP_SPECS), 13)
        # The order is the table's: look first, done last.
        self.assertEqual([tool.id for tool in tools.desktop_tools(control())],
                         [spec.tool for spec in tools.DESKTOP_SPECS])
        self.assertEqual(tools.DESKTOP_SPECS[0].tool, "desktop.look")
        self.assertEqual(tools.DESKTOP_SPECS[-1].tool, "desktop.done")

    async def test_switching_actions_off_leaves_only_look_and_ask_user(self):
        shell = control(allow_actions=False)
        self.assertEqual([tool.id for tool in tools.desktop_tools(shell)],
                         ["desktop.look", "desktop.zoom", "desktop.ask_user"])
        # The flag lives on the control too, which is what the loop sets from `turn.start`.
        self.assertEqual([tool.id for tool in tools.desktop_tools(control(), allow_actions=False)],
                         ["desktop.look", "desktop.zoom", "desktop.ask_user"])
        self.assertEqual(len(tools.desktop_tools(control())), 13)

    async def test_every_tool_waits_longer_than_the_action_it_asks_for(self):
        # The executor would end a call at its own deadline; the action's 30 s wait must be
        # what ends a silent client, or every slow portal action would read as a failure.
        for tool in tools.desktop_tools(control()):
            with self.subTest(tool=tool.id):
                self.assertEqual(tool.access, "read")
                self.assertGreater(tool.timeout, protocol.ACTION_RESULT_TIMEOUT_SECONDS)

    async def test_a_click_reaches_the_client_as_the_table_shows_it(self):
        session = FakeSession([accepted()])
        await handler_for(control(session), "desktop.click")(
            tools.ClickArguments(x=500, y=500, why="Open the  Downloads folder")
        )
        [request] = session.asked
        self.assertEqual(request.tool, "desktop.click")
        # 02's own example: the middle of the grid is the middle of the 1280×720 frame; `why` and `irreversible` are the server's.
        self.assertEqual(request.args, {"x": 640, "y": 360, "button": "left", "count": 1})
        self.assertEqual(request.why, "Open the Downloads folder")
        self.assertEqual(session.timeouts, [protocol.ACTION_RESULT_TIMEOUT_SECONDS])

    async def test_the_argument_models_hold_the_bounds_of_the_table(self):
        self.assertEqual(tools.ClickArguments(x=0, y=0).count, 1)
        for arguments in (
            {"x": 1001, "y": 10},                    # past the grid: a pixel, not a grid point
            {"x": 10, "y": 1001},
            {"x": -1, "y": 10},
            {"x": 10, "y": 10, "count": 4},
            {"x": 10, "y": 10, "button": "side"},
            {"x": 10, "y": 10, "elsewhere": True},   # unknown fields are refused
            {"x": "left", "y": 10},                  # and so is a word for a coordinate
            {"x": [1, 2, 3], "y": 10},
            {"x": True, "y": 10},
        ):
            with self.subTest(arguments=arguments):
                with self.assertRaises(ValidationError):
                    tools.ClickArguments(**arguments)
        with self.assertRaises(ValidationError):     # a scroll that says no direction
            tools.ScrollArguments(x=10, y=10)
        with self.assertRaises(ValidationError):     # half a point
            tools.TypeArguments(text="hello", x=10)
        with self.assertRaises(ValidationError):     # the type cap is 500 characters
            tools.TypeArguments(text="x" * (protocol.TYPE_TEXT_MAX_LENGTH + 1))
        with self.assertRaises(ValidationError):
            tools.WaitArguments(seconds=0.4)
        with self.assertRaises(ValidationError):
            tools.DoneArguments(summary="   ")
        self.assertEqual(tools.ScrollArguments(x=10, y=10, direction="up", amount=3).steps(),
                         {"dx": 0, "dy": -3})

    async def test_a_long_why_is_cut_rather_than_refused(self):
        # The overlay has one line; a wordy model must not lose the action over it.
        arguments = tools.ClickArguments(x=1, y=2, why="  " + "very " * 60)
        self.assertEqual(len(arguments.why), protocol.WHY_MAX_LENGTH)


# -- Confirmations (02, 06 §6.4) --------------------------------------------------------------


class ConfirmationTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_tool_in_the_confirm_list_asks_first(self):
        session = FakeSession([accepted()])
        shell = control(session, settings=DesktopSettings(confirm_tools=["desktop.click"]))
        await handler_for(shell, "desktop.click")(tools.ClickArguments(x=10, y=20))
        self.assertTrue(session.asked[0].needs_confirmation)

    async def test_type_submit_asks_because_the_setting_says_so(self):
        session = FakeSession([accepted()])
        await handler_for(control(session), "desktop.click")(tools.ClickArguments(x=10, y=20))
        self.assertFalse(session.asked[0].needs_confirmation)
        await handler_for(control(FakeSession([accepted()])), "desktop.type_submit")(
            tools.TypeSubmitArguments(text="hello")
        )
        session = FakeSession([accepted()])
        await handler_for(control(session), "desktop.type_submit")(
            tools.TypeSubmitArguments(text="hello")
        )
        self.assertTrue(session.asked[0].needs_confirmation)

    async def test_a_wildcard_in_the_confirm_list_asks_about_every_action(self):
        session = FakeSession([accepted()])
        shell = control(session, settings=DesktopSettings(confirm_tools=["desktop.*"]))
        await handler_for(shell, "desktop.click")(tools.ClickArguments(x=10, y=20))
        self.assertTrue(session.asked[0].needs_confirmation)

    async def test_an_irreversible_call_forces_the_question_itself(self):
        session = FakeSession([accepted()])
        await handler_for(control(session, settings=DesktopSettings(confirm_tools=[])),
                          "desktop.type")(tools.TypeArguments(text="delete", irreversible=True))
        self.assertTrue(session.asked[0].needs_confirmation)
        plain = FakeSession([accepted()])
        await handler_for(control(plain, settings=DesktopSettings(confirm_tools=[])),
                          "desktop.type")(tools.TypeArguments(text="hello"))
        self.assertFalse(plain.asked[0].needs_confirmation)


# -- Declines, silence and the frames that come back -----------------------------------------


class ResultTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_declined_action_is_never_asked_twice_in_the_same_words(self):
        session = FakeSession([declined])
        shell = control(session)
        first = await handler_for(shell, "desktop.click")(tools.ClickArguments(x=10, y=20))
        self.assertEqual(first.data, {"ok": False, "note": "user declined"})
        again = await handler_for(shell, "desktop.click")(tools.ClickArguments(x=10, y=20))
        self.assertEqual(len(session.asked), 1)          # the user was asked exactly once
        self.assertTrue(again.data["declined"])
        self.assertIn("do not repeat", again.data["note"].casefold())

    async def test_another_action_after_a_decline_is_still_offered(self):
        session = FakeSession([declined, accepted()])
        shell = control(session)
        await handler_for(shell, "desktop.click")(tools.ClickArguments(x=10, y=20))
        second = await handler_for(shell, "desktop.click")(tools.ClickArguments(x=100, y=20))
        self.assertEqual([request.args for request in session.asked],
                         [{"x": 13, "y": 14, "button": "left", "count": 1},
                          {"x": 0, "y": 0, "button": "left", "count": 1}])   # on the 2×2 frame now
        self.assertTrue(second.data["ok"])

    async def test_a_client_that_never_answers_stops_the_turn(self):
        silent = FakeSession([None])
        shell = control(silent, timeout=0.02)
        output = await handler_for(shell, "desktop.look")(tools.LookArguments())
        self.assertFalse(output.data["ok"])
        self.assertEqual(shell.stop, "client_timeout")
        # A turn that was stopped while its action waited says so instead.
        stopped = FakeSession([None], cancelled=True)
        cancelled = control(stopped, timeout=0.02)
        await handler_for(cancelled, "desktop.look")(tools.LookArguments())
        self.assertEqual(cancelled.stop, "cancelled")

    async def test_the_turn_ends_the_action_wait_is_the_protocol_one(self):
        self.assertEqual(control().timeout, protocol.ACTION_RESULT_TIMEOUT_SECONDS)
        self.assertEqual(protocol.ACTION_RESULT_TIMEOUT_SECONDS, 30)

    async def test_a_fresh_frame_is_checked_and_handed_to_the_model(self):
        token = images.captured.set([])
        try:
            shell = control(FakeSession([accepted()]))
            await handler_for(shell, "desktop.look")(tools.LookArguments())
            self.assertEqual(images.captured.get(), [FRAME])
        finally:
            images.captured.reset(token)
        self.assertEqual(shell.pictures, 1)

    async def test_a_frame_that_is_not_a_picture_is_dropped_not_raised(self):
        # The protocol validates a frame before it gets here; this is the second lock.
        self.assertIsNone(tools.checked_frame("data:text/plain;base64,aGVsbG8="))
        self.assertIsNone(tools.checked_frame(None))
        self.assertEqual(tools.checked_frame(FRAME), FRAME)
        token = images.captured.set([])
        try:
            shell = control()
            shell.frame("data:text/plain;base64,aGVsbG8=")
            self.assertEqual(images.captured.get(), [])
        finally:
            images.captured.reset(token)
        self.assertEqual(shell.pictures, 0)

    async def test_what_the_client_says_back_is_bounded_and_never_a_picture(self):
        session = FakeSession([answered(ok=False, error="data:image/png;base64,AAAA", note="  it  failed ",
                                        active_window=protocol.ActiveWindow(app="firefox",
                                                                            title="Example"))])
        output = await handler_for(control(session), "desktop.look")(tools.LookArguments())
        self.assertEqual(output.data["error"], "[picture]")
        self.assertEqual(output.data["note"], "it failed")
        self.assertEqual(output.data["active_window"], {"app": "firefox", "title": "Example"})

    async def test_the_overlay_hears_acting_and_waiting_user(self):
        seen = []

        async def notify(state: str) -> None:
            seen.append(state)

        await handler_for(control(FakeSession([accepted()]), notify=notify),
                          "desktop.click")(tools.ClickArguments(x=1, y=2))
        await handler_for(control(FakeSession([answered(note="yes")]), notify=notify),
                          "desktop.ask_user")(tools.AskUserArguments(question="Shall I?"))
        self.assertEqual(seen, ["acting", "waiting_user"])

    async def test_done_keeps_the_summary_and_asks_the_client_nothing(self):
        session = FakeSession()
        shell = control(session)
        output = await shell.run("desktop.done", tools.DoneArguments(summary="  Opened   Downloads. "))
        self.assertEqual(output.data, {"ok": True, "done": True})
        self.assertEqual(shell.summary, "Opened Downloads.")
        self.assertEqual(session.asked, [])


# -- The household read tools a turn may call (03 §3.5) ---------------------------------------


class NoArguments(ToolArguments):
    """A stand-in argument model for the tools this test builds."""


def read_tool(tool_id: str, access: str = "read") -> Tool:
    async def handler(arguments: ToolArguments) -> ToolOutput:
        return ToolOutput({"ok": True, "tool": tool_id})

    # A write tool of the household registry always has a policy target; a read one has none.
    return Tool(tool_id, f"The {tool_id} tool.", NoArguments, handler, access,
                target_source="context" if access == "write" else "argument")


class ServerReadToolTests(unittest.IsolatedAsyncioTestCase):
    def gallery(self) -> Registry:
        return Registry([
            read_tool("web_search"), read_tool("web.fetch"), read_tool("lists.show"),
            read_tool("memory.recall"), read_tool("hive.bee.update", "write"),
        ])

    async def test_the_read_tools_are_the_grants_meet_the_owners_allowlist(self):
        chosen = tools.server_read_tools(
            self.gallery(), grants=["web_search", "web.fetch", "memory.*"],
            allowed=["web_search", "lists.show", "memory.recall", "hive.bee.update"],
        )
        self.assertEqual([tool.id for tool in chosen], ["web_search", "memory.recall"])
        # A write tool is never offered, whatever the two lists say (03 §3.2).
        self.assertNotIn("hive.bee.update", {tool.id for tool in chosen})

    async def test_an_empty_allowlist_offers_no_server_tool_at_all(self):
        self.assertEqual(tools.server_read_tools(self.gallery(), grants=["web_search"], allowed=[]),
                         [])
        # And a grant the owner did not allow is not offered either.
        self.assertEqual(
            [tool.id for tool in tools.server_read_tools(
                self.gallery(), grants=["web_search", "web.fetch"], allowed=["web_search"])],
            ["web_search"],
        )

    async def test_a_wildcard_on_either_side_matches(self):
        def ids(grants, allowed):
            return [tool.id for tool in tools.server_read_tools(
                self.gallery(), grants=grants, allowed=allowed)]

        # `prefix.*` on both sides, the way a bee's grants and the owner's list are written.
        self.assertEqual(ids(["memory.*"], ["lists.*"]), [])
        self.assertEqual(ids(["memory.*"], ["memory.*"]), ["memory.recall"])
        self.assertEqual(ids(["memory.*"], ["memory.recall"]), ["memory.recall"])
        self.assertEqual(ids(["memory.recall"], ["memory.*"]), ["memory.recall"])
        # A wildcard wide enough to cover a write tool still offers no write tool.
        self.assertEqual(ids(["hive.*"], ["hive.*"]), [])

    async def test_write_tools_are_offered_only_when_the_owner_allows_them(self):
        chosen = tools.server_read_tools(
            self.gallery(), grants=["hive.*"], allowed=["hive.bee.update"], writes=True,
        )
        self.assertEqual([tool.id for tool in chosen], ["hive.bee.update"])


# -- The half DB-08 must keep out: no household, action or MCP registry --------------------


class AbsenceTests(unittest.TestCase):
    def household_registry(self) -> Registry:
        async def build() -> Registry:
            async with httpx.AsyncClient() as client:
                state = SimpleNamespace(
                    db=None, client=client,
                    settings=Settings(api_key="fixture",
                                      primary=Backend(url="http://model.test/v1", model="fixture")),
                    approvals=Approvals(secrets.token_bytes(32)), bridge=BridgeCache(),
                    configured_tools=[], secret_box=None,
                )
                turn = Turn(text="what is on my screen?", assistant_id="biflok")
                turn._principal = Principal("dana", "verified", "adult", ("desktop",), "adult")
                registry, _access = runner.available_registry(state, turn)
                return registry

        return asyncio.run(build())

    def test_the_household_registry_binds_no_desktop_tool(self):
        registry = self.household_registry()
        # A real catalogue, not an empty one: the same registry a household turn binds.
        self.assertIn("list.show" if "list.show" in registry.tools else "lists.show", registry.tools)
        self.assertGreater(len(registry.tools), 50)
        self.assertEqual([tool_id for tool_id in registry.tools if tool_id.startswith("desktop.")],
                         [])

    def test_the_hive_action_registry_has_no_desktop_action(self):
        self.assertEqual([name for name in hive_actions.ACTIONS if name.startswith("desktop.")],
                         [])
        self.assertIn("hive.overview", hive_actions.ACTIONS)

    def test_mcp_tools_list_shows_no_desktop_tool(self):
        for can_write in (True, False):
            with self.subTest(can_write=can_write):
                token = McpToken(token_id=1, name="test", scope="full", person_key=None,
                                 can_write=can_write)
                names = {tool["name"] for tool in _tool_definitions(token)}
                self.assertIn("hive.overview", names)
                self.assertEqual([name for name in names if name.startswith("desktop.")], [])

    def test_the_loop_is_the_only_way_to_bind_a_desktop_tool(self):
        # Every desktop tool id is offered by `desktop_tools` and by nothing else in the
        # package: the registry a turn builds is the loop's, not a module-level one.
        offered = {spec.tool for spec in tools.DESKTOP_SPECS}
        self.assertEqual(offered - tools.SERVER_TOOLS, set(protocol.DESKTOP_TOOLS))
        self.assertEqual({tool.id for tool in tools.desktop_tools(control())}, offered)


def screen(*boxes, size=(1280, 720)) -> str:
    """A grey screen with these white boxes, as the PNG frame a client could send."""
    image = Image.new("RGB", size, (90, 90, 90))
    for box in boxes:
        image.paste((255, 255, 255), box)
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()


class PointingTests(unittest.IsolatedAsyncioTestCase):
    """The grid, the shapes a small model writes a point in, and the second look."""

    def test_the_point_shapes_small_models_write_are_understood(self):
        for given in ({"x": [512, 300]}, {"x": [512, 300], "y": 300}, {"x": "512, 300"},
                      {"x": "512", "y": "300"}, {"x": 512.4, "y": 299.6},
                      {"x": [500, 290, 524, 310]}, {"x": "[512, 300]"}):
            with self.subTest(given=given):
                arguments = tools.ClickArguments(**given)
                self.assertEqual((arguments.x, arguments.y), (512, 300))

    def test_the_schema_asks_for_the_target_first_and_a_call_without_it_still_runs(self):
        schema = tools.ClickArguments.model_json_schema()
        self.assertEqual(schema["required"], ["target", "x", "y"])
        names = list(schema["properties"])
        self.assertLess(names.index("target"), names.index("x"))
        self.assertEqual(tools.ClickArguments(x=1, y=2).target, "")

    async def test_a_point_is_mapped_onto_the_newest_frames_own_size(self):
        session = FakeSession([accepted()])
        shell = control(session)
        shell.current = screen(size=(1920, 800))
        await handler_for(shell, "desktop.click")(tools.ClickArguments(x=1000, y=250))
        self.assertEqual((session.asked[0].args["x"], session.asked[0].args["y"]), (1919, 200))

    async def test_a_second_look_on_a_close_up_corrects_the_point(self):
        seen = []

        async def refine(picture, target):
            seen.append((tools.frame_size(picture), target))
            return 500.0, 250.0

        session = FakeSession([accepted()])
        shell = control(session)
        shell.current, shell.refine = screen(size=(1200, 600)), refine
        await handler_for(shell, "desktop.click")(
            tools.ClickArguments(target="the Save button", x=500, y=500))
        # The close-up is the middle third: 400..800 by 200..400.
        self.assertEqual((session.asked[0].args["x"], session.asked[0].args["y"]), (600, 250))
        self.assertEqual(seen, [((1280, 640), "the Save button")])
        self.assertEqual(session.asked[0].why, "the Save button")

    async def test_a_second_look_that_fails_or_sees_nothing_keeps_the_first_point(self):
        async def fails(picture, target):
            raise RuntimeError("no model")

        async def sees_nothing(picture, target):
            return None

        for refine in (fails, sees_nothing):
            with self.subTest(refine=refine.__name__):
                session = FakeSession([accepted()])
                shell = control(session)
                shell.current, shell.refine = screen(), refine
                await handler_for(shell, "desktop.click")(
                    tools.ClickArguments(target="Save", x=500, y=500))
                self.assertEqual((session.asked[0].args["x"], session.asked[0].args["y"]),
                                 (640, 360))

    async def test_a_named_window_is_searched_when_a_point_falls_beside_it(self):
        # Dolphin is the right half; its search button is at 900,40 in a 1000x500 picture.
        window = protocol.ActiveWindow(
            app="org.kde.dolphin", title="Downloads",
            area=protocol.WindowArea(x=500, y=0, w=500, h=500))

        async def click(target, x, y, answers):
            looks = []

            async def refine(picture, _target):
                looks.append(tools.frame_size(picture))
                return answers[len(looks) - 1]

            session = FakeSession([accepted()])
            shell = control(session)
            shell.current, shell.refine, shell.window = screen(size=(1000, 500)), refine, window
            await handler_for(shell, "desktop.click")(
                tools.ClickArguments(target=target, x=x, y=y))
            args = session.asked[0].args
            return (args["x"], args["y"]), looks

        with self.subTest("the first point is in the other window"):
            point, looks = await click(
                "the search button in Dolphin", 100, 80, [(800.0, 80.0), None])
            self.assertEqual((point, looks[0], len(looks)), ((900, 40), (500, 500), 2))
        with self.subTest("the close-up led to the other window"):
            point, looks = await click(
                "the search button in Dolphin", 510, 80, [(200.0, 200.0), (800.0, 80.0)])
            self.assertEqual((point, looks[1]), ((900, 40), (500, 500)))
        with self.subTest("not seen in the window: the point is kept"):
            point, _ = await click("the search button in Dolphin", 100, 80, [None, None])
            self.assertEqual(point, (100, 40))
        with self.subTest("the dialog in front is named by its title"):
            point, looks = await click(
                "the OK button in the Downloads dialog", 100, 80, [(800.0, 80.0), None])
            self.assertEqual((point, looks[0]), ((900, 40), (500, 500)))
        with self.subTest("cut off at the side of the close-up: looked at again from the middle"):
            # 990 of 333..667 is x 663; its own close-up is 497..830, where 500 is x 663 again.
            point, looks = await click("the Reload button", 500, 500, [(990.0, 500.0), (500.0, 600.0)])
            self.assertEqual((point, len(looks)), ((664, 266), 2))
        with self.subTest("not in the close-up, but in the window in front"):
            # The middle of its close-up, 667..1000 by 0..167.
            point, looks = await click("the Reload button", 600, 80, [None, (800.0, 80.0), (500.0, 500.0)])
            self.assertEqual((point, looks[1], len(looks)), ((834, 84), (500, 500), 3))
        with self.subTest("the window look saw something its own close-up does not show"):
            point, looks = await click("the Reload button", 600, 80, [None, (800.0, 80.0), None])
            self.assertEqual((point, len(looks)), ((600, 40), 3))
        for target in ("the Reload button", "the Help item in Dolphin's menu"):
            with self.subTest(target):
                point, looks = await click(target, 100, 80, [None, None])
                self.assertEqual((point, len(looks)), ((100, 40), 2))

    async def test_a_text_field_is_looked_for_in_the_whole_window(self):
        window = protocol.ActiveWindow(app="librewolf", title="Sign up",
                                       area=protocol.WindowArea(x=0, y=0, w=640, h=720))
        looks = []

        async def refine(url, target):
            looks.append(tools.frame_size(url))
            return found

        for target, found, where, seen in (
                ("the Last name field", (300, 250), {"x": 192, "y": 180}, (640, 720)),
                ("the Last name field", None, {"x": 640, "y": 360}, (640, 720)),
                ("the clear button in the search box", None, {"x": 640, "y": 360}, (640, 720))):
            with self.subTest(target=target, found=found):
                looks.clear()
                session = FakeSession([accepted()])
                shell = control(session)
                shell.current, shell.refine, shell.window = screen(), refine, window
                await handler_for(shell, "desktop.click")(tools.ClickArguments(target=target, x=500, y=500))
                point = {key: session.asked[0].args[key] for key in ("x", "y")}
                self.assertEqual((point, looks[0]), (where, seen))

    async def test_a_point_beside_the_window_is_looked_for_in_it_first(self):
        window = protocol.ActiveWindow(app="org.kde.kate", title="a.txt",
                                       area=protocol.WindowArea(x=0, y=0, w=640, h=720))
        for answers, where in (([(800, 900), (500, 500)], (512, 600)), ([None, None], (1024, 648))):
            async def refine(url, target, answers=answers):
                return answers.pop(0) if answers else None

            session = FakeSession([accepted()])
            shell = control(session)
            shell.current, shell.refine, shell.window = screen(), refine, window
            await handler_for(shell, "desktop.click")(
                tools.ClickArguments(target="the Replace All button", x=800, y=900))
            self.assertEqual((session.asked[0].args["x"], session.asked[0].args["y"]), where)

    async def test_a_plain_click_in_a_file_list_says_what_it_did_not_do(self):
        def shows(title):
            return protocol.ActiveWindow(app="org.kde.dolphin", title=title)

        both = "Select a.txt and b.txt together"
        for task, target, extra, title, hint in (
                ("Open Box", "the Box folder", {}, "Home", tools.ONLY_SELECTED),
                ("Open Box", "the Box folder", {}, "Box", None),
                ("Open Box", "the Box folder", {"count": 2}, "Home", None),
                (both, "a.txt", {}, "Home", tools.ONE_SELECTED),
                (both, "b.txt", {"ctrl": True}, "Home", None),
                ("Delete a.txt", "a.txt", {}, "Home", None)):
            with self.subTest(target=target, extra=extra, title=title):
                shell = control(FakeSession([answered(active_window=shows(title))]))
                shell.task, shell.window = task, shows("Home")
                output = await handler_for(shell, "desktop.click")(
                    tools.ClickArguments(target=target, x=5, y=5, **extra))
                self.assertEqual(output.data.get("hint"), hint)

    async def test_a_click_in_a_file_list_does_what_its_reason_says(self):
        both, dolphin, kate = "Select a.txt and b.txt together", "org.kde.dolphin", "org.kde.kate"
        for task, app, last, click, count, ctrl in (
                (both, dolphin, "desktop.click", {"target": "b.txt", "why": "Add it to the selection"}, 1, True),
                (both, dolphin, "desktop.key", {"target": "a.txt", "why": "Add it to the selection"}, 1, None),
                ("Delete b.txt", dolphin, "desktop.click", {"target": "b.txt", "why": "Add it"}, 1, None),
                (both, kate, "desktop.click", {"target": "b.txt", "why": "Add it"}, 1, None),
                ("Go", dolphin, "", {"target": "the Box folder", "why": "Open Box"}, 2, None),
                ("Go", dolphin, "", {"target": "the Box folder", "why": "Select it"}, 1, None),
                ("Go", dolphin, "", {"target": "the Box folder in the sidebar", "why": "Open Box"}, 1, None)):
            with self.subTest(click=click, app=app, last=last):
                session = FakeSession([accepted()])
                shell = control(session)
                shell.task, shell.last, shell.two_clicks = task, last, True
                shell.window = protocol.ActiveWindow(app=app, title="Home")
                await handler_for(shell, "desktop.click")(tools.ClickArguments(x=5, y=5, **click))
                args = session.asked[0].args
                self.assertEqual((args["count"], args.get("ctrl")), (count, ctrl))
        # Until one click was seen not to open a folder, one click it stays.
        shell = control(session := FakeSession([accepted()]))
        shell.window = protocol.ActiveWindow(app=dolphin, title="Home")
        await handler_for(shell, "desktop.click")(tools.ClickArguments(x=5, y=5, target="the Box folder", why="Open Box"))
        self.assertEqual(session.asked[0].args["count"], 1)

    async def test_a_number_of_selected_things_is_not_a_question_about_a_mark(self):
        shell = control()
        for task, asked in (("Tell me which plan is selected", True), ("Tell me how many items are selected", False)):
            shell.task = task
            self.assertEqual(shell._which_asked(), asked)

    async def test_a_program_is_not_tried_under_name_after_name(self):
        session = FakeSession([answered(ok=False)] * 9)
        open_ = handler_for(control(session), "desktop.open")
        for year in range(2015, 2024):
            output = await open_(tools.OpenArguments(target=f"photoshop {year}"))
        self.assertEqual((output.data["note"], len(session.asked)),
                         (tools.NOT_INSTALLED.format(count=4), tools.MAX_NOT_OPENED))

    async def test_a_mark_is_not_searched_for_as_a_word(self):
        async def marks(picture, task):
            return []

        for task, asked in (("Which plan is selected?", 0), ("Find the phone number", 1)):
            session = FakeSession([accepted()])
            shell = control(session)
            shell.task, shell.marks = task, marks
            output = await handler_for(shell, "desktop.key")(tools.KeyArguments(keys="ctrl+f"))
            self.assertEqual((len(session.asked), output.data.get("note") == tools.MARKS_ARE_SEEN),
                             (asked, not asked))

    async def test_the_radio_button_with_a_dot_is_the_one_that_is_on(self):
        picture = Image.new("RGB", (1280, 720), "white")
        draw = ImageDraw.Draw(picture)
        for y in (100, 200):   # both dark, as in a dark theme; the first has a lighter dot
            draw.ellipse((94, y - 6, 106, y + 6), fill=(25, 25, 25))
        draw.ellipse((98, 98, 102, 102), fill=(180, 180, 180))
        buffer = io.BytesIO()
        picture.save(buffer, "PNG")
        frame = "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()

        async def refine(url, target):
            return 100 / 1.28, (100 if "Selects" in target else 200) / 0.72

        async def marks(url, task):
            return [("Selects them", "none" if wrong else tools.RADIO_MARK),
                    ("Opens them", tools.RADIO_MARK if wrong else "none")]

        for wrong in (True, False):
            shell = control(FakeSession([accepted(frame)]))
            shell.current, shell.refine, shell.marks = frame, refine, marks
            shell.task = "Which option is selected for clicking files?"
            said = await shell.unmarked("Opens them is selected.")
            self.assertEqual(said, (tools.RADIO_ON.format(name="Selects them"),
                                    tools.RADIO_REPLY.format(name="Selects them")) if wrong else None)

    async def test_a_focus_frame_around_a_file_is_no_selection(self):
        dolphin = protocol.ActiveWindow(app="org.kde.dolphin", title="Downloads",
                                        area=protocol.WindowArea(x=0, y=0, w=640, h=720))

        async def marks(url, task):
            return [("Box", mark), ("notes.txt", "none")]

        for mark, wrong in ((tools.FOCUS_MARK, (tools.NO_FILE_MARKED, tools.NO_FILE)),
                            ("filled background", None)):
            shell = control(FakeSession([accepted(screen())]))
            shell.current, shell.marks, shell.window = screen(), marks, dolphin
            shell.task = "Tell me which file is selected"
            self.assertEqual(await shell.unmarked("The Box folder is selected."), wrong)

    async def test_a_finished_move_is_said_to_be_one(self):
        shell = control(FakeSession([accepted()] * 3))
        click = handler_for(shell, "desktop.click")
        pick = tools.ClickArguments(target="Move Here in the menu", x=300, y=300)
        await handler_for(shell, "desktop.drag")(tools.DragArguments(x1=10, y1=10, x2=200, y2=200))
        self.assertEqual((await click(pick)).data["hint"], tools.MOVED)
        self.assertNotEqual((await click(pick)).data.get("hint"), tools.MOVED)   # no drop before it

    async def test_a_name_opened_with_f2_is_typed_without_a_click(self):
        session = FakeSession([accepted()] * 8)
        shell = control(session)
        key, type_ = handler_for(shell, "desktop.key"), handler_for(shell, "desktop.type")
        await key(tools.KeyArguments(keys="F2"))
        await handler_for(shell, "desktop.wait")(tools.WaitArguments(seconds=1))
        await type_(tools.TypeArguments(text="todo.txt", x=100, y=100))
        self.assertEqual([ask.tool for ask in session.asked],
                         ["desktop.key", "desktop.wait", "desktop.key", "desktop.type"])
        self.assertEqual(session.asked[2].args["keys"], "ctrl+a")
        # The name is done; the next field is clicked as usual.
        await type_(tools.TypeArguments(text="todo.txt", x=100, y=100))
        self.assertEqual(session.asked[4].tool, "desktop.click")

    async def test_return_is_not_pressed_a_fourth_time_in_a_row(self):
        session = FakeSession([accepted(screen((0, 0, 50 * n, 90))) for n in range(1, 6)])
        press = handler_for(control(session), "desktop.key")
        for _ in range(4):
            output = await press(tools.KeyArguments(keys="Return"))
        self.assertEqual((output.data["ok"], len(session.asked)), (False, 3))
        await press(tools.KeyArguments(keys="Tab"))
        self.assertNotIn("not pressed", str((await press(tools.KeyArguments(keys="Return"))).data))

    async def test_a_reply_that_only_points_at_the_screen_has_no_answer(self):
        vague = "The article is loaded. The first sentence is clearly visible."
        for task, reply, missing in (
                ("Tell me the first sentence", vague, True),
                ("Open the article", vague, False),
                ("Tell me the result", "The result 4736 is shown.", False)):
            with self.subTest(task=task, reply=reply):
                shell = control()
                shell.task = task
                self.assertEqual(shell.unanswered(reply), missing)

    async def test_the_pointer_leaves_the_list_before_a_choice_is_read(self):
        window = protocol.ActiveWindow(app="systemsettings", title="Colors",
                                       area=protocol.WindowArea(x=100, y=50, w=400, h=300))
        for task, confirm, asked in (
                ("Which scheme is selected?", [], ["desktop.scroll", "desktop.move"]),
                ("Which scheme is selected?", ["desktop.move"], ["desktop.scroll"]),
                ("Scroll down", [], ["desktop.scroll"])):
            session = FakeSession([accepted(screen()), accepted(screen())])
            shell = control(session, settings=DesktopSettings(confirm_tools=confirm))
            shell.task, shell.window, shell.current = task, window, screen()
            await handler_for(shell, "desktop.scroll")(tools.ScrollArguments(x=300, y=300, direction="down"))
            self.assertEqual([ask.tool for ask in session.asked], asked)
        self.assertEqual(shell._aside(), {"x": 300, "y": 58})

    async def test_only_a_question_about_a_choice_is_checked(self):
        for task, asks in (("tell me which colour scheme is selected", True), ("What's my current theme?", True),
                           ("which plan is active", True), ("Select the first file", False),
                           ("tell me the first sentence", False), ("Which file is newest?", False),
                           ("fortæl mig hvilket farveskema der er valgt", True),
                           ("Vælg den første fil", False)):
            self.assertEqual(tools.WHICH_CHOSEN.search(task) is not None, asks, task)
        for reply, honest in (("None of them is marked as selected.", True),
                              ("I can't tell which scheme is selected.", True),
                              ("Breeze Light is selected. I could not read the rest.", False),
                              ("The selected one is Breeze Light. Nothing was changed.", False),
                              ("Jeg kan ikke se hvilket der er valgt.", True),
                              ("Breeze Light.", False)):
            self.assertEqual(tools.admits(reply), honest, reply)

    async def test_a_click_back_to_a_screen_already_seen_is_pointed_out(self):
        view, menu = screen((0, 60, 300, 500)), screen((400, 60, 700, 500))
        digit = [screen((0, 0, 60 * n, 100)) for n in (1, 2, 3)]

        async def hints(*steps):
            session = FakeSession([accepted(frame) for _, frame in steps])
            shell = control(session)
            shell.current = screen()
            click = handler_for(shell, "desktop.click")
            return ["hint" in (await click(tools.ClickArguments(target="it", x=x, y=40))).data
                    for x, _ in steps]

        # Two menus, back and forth.
        self.assertEqual(await hints((100, view), (300, menu), (100, view), (300, menu)),
                         [False, False, True, True])
        # Round and round among screens it knows, in no order: that ends too.
        places = {100: view, 300: menu, 500: screen((800, 60, 1200, 500))}
        order = (100, 300, 500, 300, 100, 500, 100, 300)
        session = FakeSession([accepted(places[x]) for x in order])
        shell = control(session)
        shell.current = screen()
        for x in order:
            output = await handler_for(shell, "desktop.click")(tools.ClickArguments(target="it", x=x, y=40))
        self.assertEqual((output.data["note"], len(session.asked)), (tools.CIRCLES, 7))
        # A menu that the second click closes and the third opens again.
        self.assertEqual(await hints((100, view), (100, screen()), (100, view)),
                         [False, False, True])
        # The same button of a calculator three times: each click changes the display.
        self.assertEqual(await hints(*((100, frame) for frame in digit)), [False] * 3)
        # A click that did nothing has its own answer.
        self.assertEqual(await hints((100, view), (100, view)), [False, False])

    async def test_a_save_dialog_a_scroll_and_a_failed_open_say_what_to_do(self):
        async def hint(tool, arguments, title="", ok=True, times=1):
            window = protocol.ActiveWindow(app="kate", title=title)
            session = FakeSession([lambda request: protocol.ActionResult(
                re=request.id, ok=ok, frame=FRAME, active_window=window)] * times)
            shell = control(session)
            for _ in range(times):
                output = await handler_for(shell, tool)(arguments)
            return output.data, len(session.asked)

        for title in ("Save File — Kate", "Save", "Gem som"):
            data, _ = await hint("desktop.key", tools.KeyArguments(keys="ctrl+s"), title)
            self.assertEqual(data["hint"], tools.SAVE_WHERE)
        data, _ = await hint("desktop.key", tools.KeyArguments(keys="ctrl+s"), "Saved.txt — Kate")
        self.assertNotIn("hint", data)
        data, _ = await hint(
            "desktop.type", tools.TypeArguments(text="~/Downloads/a.txt"), "Save File — Kate")
        self.assertNotIn("hint", data)
        data, _ = await hint("desktop.scroll", tools.ScrollArguments(x=500, y=500, direction="down"))
        self.assertEqual(data["hint"], tools.HOVERED)
        opening = tools.OpenArguments(target="gnome-control-center")
        data, _ = await hint("desktop.open", opening, ok=False)
        self.assertEqual(data["hint"], tools.NOT_OPENED)
        data, asked = await hint("desktop.open", opening, ok=False, times=4)
        self.assertEqual((data["ok"], asked), (False, tools.MAX_FRUITLESS))

    async def test_a_click_that_did_nothing_is_looked_at_again_a_moment_later(self):
        still, opened = screen(), screen((600, 100, 900, 500))

        async def click(*answers, settings=None):
            session = FakeSession([accepted(frame) if isinstance(frame, str) else frame
                                   for frame in answers])
            shell = control(session, settings=settings)
            shell.current, shell.patience = still, 2.0
            output = await handler_for(shell, "desktop.click")(tools.ClickArguments(x=500, y=500))
            return output.data, [request.tool for request in session.asked], shell

        data, asked, shell = await click(still, opened)
        self.assertEqual(asked, ["desktop.click", "desktop.wait"])
        self.assertEqual((data["screen"], shell.current, shell.pictures),
                         (tools.SCREEN_NOTES[tools.vision.CHANGED], opened, 1))
        data, asked, _ = await click(opened)
        self.assertEqual(asked, ["desktop.click"])
        data, asked, _ = await click(still, still)
        self.assertEqual((data["ok"], data["screen"]),
                         (True, tools.SCREEN_NOTES[tools.vision.UNCHANGED]))
        # The click ran, so a wait that is refused does not make it a failure.
        data, asked, _ = await click(still, declined)
        self.assertTrue(data["ok"])
        # An owner who is asked about every action is not asked about this one too.
        _, asked, _ = await click(
            still, settings=DesktopSettings(confirm_tools=["desktop.*"]))
        self.assertEqual(asked, ["desktop.click"])

    async def test_a_scroll_says_its_direction_and_the_client_gets_signed_steps(self):
        session = FakeSession([accepted()])
        await handler_for(control(session), "desktop.scroll")(
            tools.ScrollArguments(x=500, y=500, direction="down", amount=4))
        self.assertEqual(session.asked[0].args, {"x": 640, "y": 360, "dx": 0, "dy": 4})

    async def test_zoom_is_answered_here_with_the_whole_screen_and_the_close_up(self):
        token = images.captured.set([])
        try:
            session = FakeSession()
            shell = control(session)
            shell.current = screen()
            output = await handler_for(shell, "desktop.zoom")(tools.ZoomArguments(x=0, y=0))
            pictures = images.captured.get()
        finally:
            images.captured.reset(token)
        self.assertTrue(output.data["ok"])
        self.assertEqual(session.asked, [])
        self.assertEqual(pictures[0], shell.current)
        self.assertEqual(len(pictures), 2)
        without = await handler_for(control(), "desktop.zoom")(tools.ZoomArguments(x=0, y=0))
        self.assertFalse(without.data["ok"])

    async def test_open_sends_the_program_and_a_click_keeps_its_words_here(self):
        session = FakeSession([accepted()] * 2)
        shell = control(session)
        await handler_for(shell, "desktop.open")(tools.OpenArguments(target="dolphin"))
        await handler_for(shell, "desktop.click")(tools.ClickArguments(target="OK", x=1, y=1))
        self.assertEqual(session.asked[0].args, {"target": "dolphin"})
        self.assertNotIn("target", session.asked[1].args)

    async def test_a_click_that_lands_in_another_program_is_pointed_out(self):
        session = FakeSession([answered(active_window=protocol.ActiveWindow(app=app, title=""))
                               for app in ("org.kde.dolphin", "org.kde.dolphin", "kilo")])
        shell = control(session)
        await handler_for(shell, "desktop.open")(tools.OpenArguments(target="dolphin"))
        click = handler_for(shell, "desktop.click")
        self.assertNotIn("warning", (await click(tools.ClickArguments(x=500, y=500))).data)
        strayed = (await click(tools.ClickArguments(x=100, y=700))).data["warning"]
        self.assertIn("kilo is in front now, dolphin was before", strayed)

    async def test_movement_beside_the_window_does_not_count_as_a_result(self):
        window = protocol.ActiveWindow(app="dolphin", title="Downloads",
                                       area=protocol.WindowArea(x=600, y=200, w=600, h=400))

        def ticking(index, *more):  # a level meter in the corner, never the same twice
            return screen((10 + index * 20, 5, 26 + index * 20, 21), *more)

        session = FakeSession([accepted(ticking(index), active_window=window) for index in range(9)])
        shell = control(session)
        press = handler_for(shell, "desktop.key")
        results = [(await press(tools.KeyArguments(keys="ctrl+2"))).data for _ in range(4)]
        self.assertEqual(results[1]["screen"], tools.SCREEN_NOTES[tools.vision.UNCHANGED]
                         + tools.KEYS_GO_TO.format(title="Downloads"))
        self.assertEqual(results[3]["note"], tools.STUCK_NOTE)
        # A click beside the window is judged by the whole screen.
        click = handler_for(shell, "desktop.click")
        beside = (await click(tools.ClickArguments(x=100, y=900))).data
        self.assertEqual(beside["screen"], tools.SCREEN_NOTES[tools.vision.DETAIL])

    async def test_a_change_in_the_window_still_counts(self):
        window = protocol.ActiveWindow(app="dolphin", title="Downloads",
                                       area=protocol.WindowArea(x=600, y=200, w=600, h=400))
        session = FakeSession([accepted(screen((620 + index * 40, 300, 650 + index * 40, 330)),
                                        active_window=window) for index in range(6)])
        press = handler_for(control(session), "desktop.key")
        for _ in range(5):
            self.assertTrue((await press(tools.KeyArguments(keys="Down"))).data["ok"])

    async def test_click_and_escape_without_end_is_stopped(self):
        session = FakeSession([accepted(screen((index * 60, 0, index * 60 + 50, 400)))
                               for index in range(20)])
        shell = control(session)
        for _ in range(tools.MAX_CLICKS):
            self.assertTrue((await handler_for(shell, "desktop.click")(
                tools.ClickArguments(x=100, y=700))).data["ok"])
            await handler_for(shell, "desktop.key")(tools.KeyArguments(keys="Escape"))
        refused = await handler_for(shell, "desktop.click")(tools.ClickArguments(x=100, y=700))
        self.assertEqual(refused.data["note"], tools.STUCK_NOTE)

    async def test_switching_windows_without_end_is_sent_to_open(self):
        session = FakeSession([accepted(screen((index * 90, 0, index * 90 + 80, 400))) for index in range(12)])
        shell = control(session)
        key = handler_for(shell, "desktop.key")
        for _ in range(tools.MAX_SWITCHES):
            self.assertTrue((await key(tools.KeyArguments(keys="alt+tab"))).data["ok"])
        await handler_for(shell, "desktop.look")(tools.LookArguments())
        refused = await key(tools.KeyArguments(keys="alt+tab"))
        self.assertEqual(refused.data["note"], tools.SWITCH_NOTE)
        await handler_for(shell, "desktop.open")(tools.OpenArguments(target="dolphin"))
        self.assertTrue((await key(tools.KeyArguments(keys="alt+tab"))).data["ok"])

    async def test_zooming_without_end_is_refused_until_something_is_done(self):
        session = FakeSession([accepted()] * 2)
        shell = control(session)
        shell.current = screen()
        zoom = handler_for(shell, "desktop.zoom")
        for _ in range(tools.MAX_ZOOMS):
            self.assertTrue((await zoom(tools.ZoomArguments(x=500, y=500))).data["ok"])
        await handler_for(shell, "desktop.look")(tools.LookArguments())          # looking is no action
        refused = await zoom(tools.ZoomArguments(x=100, y=100))
        self.assertEqual(refused.data, {"ok": False, "note": tools.ZOOMED_ENOUGH})
        await handler_for(shell, "desktop.key")(tools.KeyArguments(keys="Escape"))
        self.assertTrue((await zoom(tools.ZoomArguments(x=100, y=100))).data["ok"])


class TypingTests(unittest.IsolatedAsyncioTestCase):
    async def test_typing_into_a_field_clicks_it_selects_what_it_holds_and_types(self):
        session = FakeSession([accepted(), accepted(), accepted()])
        await handler_for(control(session), "desktop.type")(tools.TypeArguments(
            target="Name", x=500, y=500, replace=True, text="Dana", irreversible=True))
        self.assertEqual([(request.tool, request.args) for request in session.asked], [
            ("desktop.click", {"x": 640, "y": 360, "button": "left", "count": 1}),
            ("desktop.key", {"keys": "ctrl+a"}), ("desktop.type", {"text": "Dana"})])
        # Only the step the model marked is asked about, not the click that leads to it.
        self.assertEqual([request.needs_confirmation for request in session.asked],
                         [False, False, True])

    async def test_an_address_typed_after_ctrl_l_keeps_the_selection(self):
        session = FakeSession([accepted()] * 2)
        shell = control(session)
        await handler_for(shell, "desktop.key")(tools.KeyArguments(keys="ctrl+l"))
        output = await handler_for(shell, "desktop.type")(
            tools.TypeArguments(target="Address", x=700, y=70, text="~/Downloads"))
        self.assertEqual([request.tool for request in session.asked], ["desktop.key", "desktop.type"])
        self.assertNotIn("hint", output.data)

    async def test_ctrl_l_does_not_swallow_the_click_of_another_field(self):
        session = FakeSession([accepted()] * 5)
        shell = control(session)
        await handler_for(shell, "desktop.key")(tools.KeyArguments(keys="ctrl+l"))
        await handler_for(shell, "desktop.type")(tools.TypeArguments(x=500, y=500, text="Dana"))
        await handler_for(shell, "desktop.type")(tools.TypeArguments(x=500, y=500, text="/tmp"))
        self.assertEqual([request.tool for request in session.asked], [
            "desktop.key", "desktop.click", "desktop.type", "desktop.click", "desktop.type"])

    async def test_a_file_list_is_handed_over_as_text_with_files_apart_from_folders(self):
        dolphin = protocol.ActiveWindow(app="org.kde.dolphin", title="Downloads")
        kate = protocol.ActiveWindow(app="org.kde.kate", title="notes.txt")
        full = ["thunderbird.tmp | 1 item | 21/12/2026 at 14.09", "hp | 53 items | 11/12/2026 at 16.26",
                "a b.eml | 186,5 KiB | 24/11/2026 at 06.21", "cut.pdf | 126,5 | ", "no columns"]
        asked = []

        async def read(picture):
            asked.append(picture)
            return seen.pop(0)

        async def fails(picture):
            raise TimeoutError

        shell = control(FakeSession([accepted(active_window=window) for window in (
            dolphin, dolphin, dolphin, dolphin, kate, dolphin)]))
        shell.read, seen = read, [["cut.pdf | 126,5 | "], full]
        press, click = handler_for(shell, "desktop.key"), handler_for(shell, "desktop.click")
        cut = (await press(tools.KeyArguments(keys="ctrl+3"))).data
        self.assertEqual((cut.get("list"), cut["tip"]),
                         (None, tools.PROGRAM_TIPS["dolphin"]["ctrl+3"]))
        close = tools.ClickArguments(x=930, y=70, target="the Close button in the toolbar")
        shown = (await click(close)).data
        self.assertNotIn("tip", shown)
        self.assertEqual(shown["list"], {
            "note": tools.ROWS_READ, "files": ["a b.eml | 186,5 KiB | 24/11/2026 at 06.21"],
            "folders": full[:2], "newest_folder": full[0], "oldest_folder": full[1]})
        # Still cut off: a click for the column is answered with how to make room for it.
        shell.read, seen = read, [[]]
        header = tools.ClickArguments(x=860, y=101, target="the Modified column header")
        self.assertEqual((await click(header)).data["tip"], tools.PROGRAM_TIPS["dolphin"]["ctrl+3"])
        # Another click, another program or a failed reading leaves the picture to speak.
        self.assertNotIn("list", (await click(tools.ClickArguments(x=1, y=1, target="hp"))).data)
        self.assertNotIn("list", (await press(tools.KeyArguments(keys="ctrl+3"))).data)
        self.assertEqual(len(asked), 3)
        shell.read = fails
        self.assertNotIn("list", (await press(tools.KeyArguments(keys="ctrl+3"))).data)

    async def test_the_newest_and_the_largest_file_are_worked_out(self):
        rows = ["b | 683,9 KiB | 23/11/2026 at 07.55", "c | 2 B | 1/12/2026 at 06.21",
                "a | 1,9 MiB | 22/11/2026 at 18.36", "d | 1.000,5 KiB | 11/24/2026 6:21",
                "sub | 9 items | 21/12/2026 at 14.09"]
        found = tools.file_rows(rows)
        self.assertEqual({key: row[0] for key, row in found.items() if key.endswith("_file")}, {
            "newest_file": "c", "oldest_file": "a", "largest_file": "a", "smallest_file": "c"})
        self.assertEqual((found["files"], found["folders"]), (rows[:4], rows[4:]))
        # A date it cannot read could be the newest, so nothing is said about dates then.
        unread = tools.file_rows([*rows, "e | 5 MiB | 5 minutes ago"])
        self.assertNotIn("newest_file", unread)
        self.assertEqual(unread["largest_file"][0], "e")
        self.assertIsNone(tools.file_rows(["a | 126,5 | ", "", "x | y | z"]))

    async def test_a_program_tip_comes_once_and_after_the_keys_it_is_about(self):
        dolphin = protocol.ActiveWindow(app="org.kde.dolphin", title="Downloads")
        kate = protocol.ActiveWindow(app="org.kde.kate", title="notes.txt")
        shell = control(FakeSession([accepted(active_window=window) for window in (
            dolphin, dolphin, dolphin, dolphin, kate, kate)]))
        press = handler_for(shell, "desktop.key")
        tips = tools.PROGRAM_TIPS["dolphin"]
        said = [(await press(tools.KeyArguments(keys=keys))).data.get("tip") for keys in (
            "Return", "Tab", "Ctrl+3", "F3", "ctrl+3", "Tab")]
        self.assertEqual(said, [tips[""], None, tips["ctrl+3"], None, tools.PROGRAM_TIPS["kate"][""], None])

    async def test_an_address_typed_where_a_click_landed_comes_with_a_hint(self):
        session = FakeSession([accepted()] * 2)
        output = await handler_for(control(session), "desktop.type")(
            tools.TypeArguments(x=700, y=70, text="~/Downloads"))
        self.assertEqual(output.data["hint"], tools.INSIDE_ADDRESS)

        session = FakeSession([accepted()] * 2)
        shell = control(session)
        await handler_for(shell, "desktop.click")(
            tools.ClickArguments(target="Address", x=700, y=70))
        output = await handler_for(shell, "desktop.type")(tools.TypeArguments(text="~/Downloads"))
        self.assertEqual(output.data["hint"], tools.INSIDE_ADDRESS)
        # Nothing is selected on its own: in a document that would overwrite all of it.
        self.assertNotIn("desktop.key", [request.tool for request in session.asked])

    async def test_typing_over_a_cell_does_not_select_the_sheet(self):
        for app, target, keys in (("libreoffice-calc", "cell A1", 0), ("libreoffice-calc", "the Name Box", 1),
                                  ("org.kde.kate", "cell A1", 1)):
            session = FakeSession([accepted()] * 3)
            shell = control(session)
            shell.window = protocol.ActiveWindow(app=app, title="x")
            await handler_for(shell, "desktop.type")(
                tools.TypeArguments(target=target, x=50, y=50, replace=True, text="12"))
            self.assertEqual([ask.tool for ask in session.asked].count("desktop.key"), keys)

    async def test_a_local_address_in_a_browser_gets_the_real_home_folder(self):
        for app, text, typed in (
                ("librewolf", "~/Documents/a.html", "file://~/Documents/a.html"),
                ("librewolf", "file:///home/user/Documents/a b.html", "file://~/Documents/a b.html"),
                ("librewolf", "/home/person/a.html", "/home/person/a.html"),
                ("librewolf", "example.org/~anna", "example.org/~anna"),
                ("org.kde.dolphin", "~/Documents", "~/Documents")):
            session = FakeSession([accepted()])
            shell = control(session)
            shell.window = protocol.ActiveWindow(app=app, title="x")
            await handler_for(shell, "desktop.type")(tools.TypeArguments(text=text))
            self.assertEqual(session.asked[0].args, {"text": typed})

    async def test_a_field_without_a_name_is_asked_for_one(self):
        async def refine(url, target):
            return 500, 500

        session = FakeSession([accepted()] * 4)
        shell = control(session)
        shell.current, shell.refine = screen(), refine
        type_ = handler_for(shell, "desktop.type")
        nameless = await type_(tools.TypeArguments(x=5, y=5, text="Holm"))
        self.assertEqual((nameless.data["note"], session.asked), (tools.NAME_THE_FIELD, []))
        await type_(tools.TypeArguments(x=5, y=5, text="Holm", target="the Last name field"))
        await type_(tools.TypeArguments(text="Holm"))
        self.assertEqual([ask.tool for ask in session.asked],
                         ["desktop.click", "desktop.type", "desktop.type"])

    async def test_the_same_text_is_not_typed_without_end(self):
        session = FakeSession([accepted(screen((0, 0, 50 * n, 90))) for n in range(1, 9)])
        type_ = handler_for(control(session), "desktop.type")
        for _ in range(tools.MAX_SAME_TEXT):
            self.assertTrue((await type_(tools.TypeArguments(text="zebra"))).data["ok"])
        self.assertEqual((await type_(tools.TypeArguments(text="zebra"))).data["note"],
                         tools.SAME_TEXT.format(count=tools.MAX_SAME_TEXT))
        self.assertTrue((await type_(tools.TypeArguments(text="heron"))).data["ok"])

    async def test_a_window_that_is_left_is_read_first(self):
        async def note(picture, task):
            asked.append(task)
            if fails:
                raise TimeoutError
            return "Chair,120"

        for fails, text in ((False, "Chair,120"), (True, None)):
            asked = []
            shell = control(FakeSession([accepted()] * 3))
            shell.current, shell.note, shell.task = screen(), note, "Add the prices"
            open_ = handler_for(shell, "desktop.open")
            self.assertNotIn("window_you_left", (await open_(tools.OpenArguments(target="kate"))).data)
            await handler_for(shell, "desktop.key")(tools.KeyArguments(keys="ctrl+o"))
            left = (await open_(tools.OpenArguments(target="kcalc"))).data
            self.assertEqual((left["ok"], left.get("window_you_left", {}).get("text"), asked),
                             (True, text, ["Add the prices"]))

    async def test_ctrl_goes_to_the_app_only_when_it_is_held(self):
        session = FakeSession([accepted()] * 3)
        shell = control(session)
        for ctrl in (True, False):
            await handler_for(shell, "desktop.click")(tools.ClickArguments(x=1, y=1, ctrl=ctrl))
        await handler_for(shell, "desktop.open")(tools.OpenArguments(target="kcalc"))
        self.assertEqual([ask.args.get("ctrl") for ask in session.asked], [True, None, None])
        self.assertEqual(session.asked[2].args, {"target": "kcalc"})

    async def test_a_refused_click_types_nothing(self):
        session = FakeSession([declined, accepted()])
        output = await handler_for(control(session), "desktop.type")(
            tools.TypeArguments(x=500, y=500, text="Dana"))
        self.assertEqual([request.tool for request in session.asked], ["desktop.click"])
        self.assertFalse(output.data["ok"])


class FeedbackTests(unittest.IsolatedAsyncioTestCase):
    """What the model is told about the picture, and the action that keeps doing nothing."""

    async def test_the_same_round_is_not_begun_a_third_time(self):
        closed, opened = screen(), screen((0, 500, 900, 700))
        rounds = [("ctrl+h", opened), ("Escape", closed)]
        session = FakeSession([accepted(frame) for _, frame in rounds * 2] + [accepted(opened)])
        shell = control(session)
        shell.current = closed
        press = handler_for(shell, "desktop.key")
        for keys, _ in rounds * 2:
            self.assertTrue((await press(tools.KeyArguments(keys=keys))).data["ok"])
        self.assertEqual((await press(tools.KeyArguments(keys="ctrl+h"))).data["note"], tools.LOOPED)
        self.assertTrue((await press(tools.KeyArguments(keys="ctrl+r"))).data["ok"])

        # Paging repeats its steps on a new screen every time, and goes on.
        pages = [screen((0, 0, 100 * n, 700)) for n in range(1, 9)]
        shell = control(FakeSession([accepted(page) for page in pages]))
        shell.current = screen()
        press = handler_for(shell, "desktop.key")
        for keys in ("PageDown", "ctrl+Right") * 4:
            self.assertTrue((await press(tools.KeyArguments(keys=keys))).data["ok"])

    async def test_a_copy_and_a_greeting_say_what_to_do(self):
        async def press(keys, title, times=1, task=""):
            window = protocol.ActiveWindow(app="soffice", title=title)
            shell = control(FakeSession([accepted(screen(), active_window=window)] * times))
            shell.current, shell.task = screen(), task
            for _ in range(times):
                output = await handler_for(shell, "desktop.key")(tools.KeyArguments(keys=keys))
            return output.data

        self.assertEqual((await press("ctrl+c", "Downloads", 3))["screen"], tools.COPIED)
        self.assertEqual((await press("ctrl+c", "Downloads", task="Move a.txt into Box"))["screen"],
                         tools.MOVE_NOT_COPY)
        self.assertIn("Press Escape", (await press("ctrl+o", "Welcome to LibreOffice!"))["hint"])
        self.assertNotIn("hint", await press("ctrl+o", "Welcome — Kate"))
        self.assertIn("'Progress Dialog'", (await press("Tab", "Progress Dialog"))["screen"])

    def test_two_frames_are_unchanged_a_detail_or_changed(self):
        plain = screen()
        self.assertEqual(vision.difference(plain, screen()), (vision.UNCHANGED, False))
        self.assertEqual(vision.difference(plain, screen((100, 100, 116, 116))), (vision.DETAIL, True))
        self.assertEqual(vision.difference(plain, screen((100, 100, 700, 500))), (vision.CHANGED, True))
        self.assertEqual(vision.difference(plain, screen((100, 100, 116, 116)), (200, 200, 400, 400)),
                         (vision.DETAIL, False))
        self.assertIsNone(vision.difference(plain, "data:image/png;base64,AAAA"))

    async def test_the_same_action_that_changes_nothing_is_run_twice_and_then_refused(self):
        still = screen()
        session = FakeSession([accepted(still) for _ in range(4)])
        shell = control(session)
        shell.current = still
        click = handler_for(shell, "desktop.click")
        first = await click(tools.ClickArguments(x=500, y=500))
        self.assertIn("Nothing on the screen changed", first.data["screen"])
        await handler_for(shell, "desktop.wait")(tools.WaitArguments(seconds=1.0))
        await click(tools.ClickArguments(x=501, y=502))         # the same place, near enough
        third = await click(tools.ClickArguments(x=500, y=500))
        self.assertEqual(len(session.asked), 3)                 # two clicks and the wait
        self.assertEqual(third.data, {"ok": False, "note": tools.STUCK_NOTE})
        await click(tools.ClickArguments(x=100, y=500))         # somewhere else is welcome
        self.assertEqual(len(session.asked), 4)

    async def test_a_repeat_that_does_something_is_never_refused(self):
        frames = [screen((0, 0, 200 + 100 * step, 700)) for step in range(5)]
        session = FakeSession([accepted(frame) for frame in frames])
        shell = control(session)
        shell.current = screen()
        for _ in frames:
            output = await handler_for(shell, "desktop.key")(tools.KeyArguments(keys="Down"))
            self.assertEqual(output.data["screen"], "The screen changed.")
        self.assertEqual(len(session.asked), 5)


if __name__ == "__main__":
    unittest.main()


def test_look_accepts_the_why_models_pass_to_every_desktop_tool():
    from biflok.desktop.tools import LookArguments

    assert LookArguments.model_validate({"why": "check the results"}).why == "check the results"
    assert LookArguments.model_validate({}).why is None


class DesktopOpenToolTests(unittest.TestCase):
    def test_open_takes_a_name_or_an_address_and_is_offered_only_when_driving(self):
        spec = next(spec for spec in tools.DESKTOP_SPECS if spec.tool == "desktop.open")
        self.assertEqual(spec.arguments(target="  firefox ").target, "firefox")
        self.assertEqual(spec.arguments(target="https://example.org").target, "https://example.org")
        with self.assertRaises(ValueError):
            spec.arguments(target="")
        with self.assertRaises(ValueError):
            spec.arguments(target="x" * 201)
        self.assertNotIn("desktop.open",
                         [tool.id for tool in tools.desktop_tools(control(allow_actions=False))])
