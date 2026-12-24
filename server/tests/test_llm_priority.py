"""Live turns come first on the model, and a stalled voice stream fails over in time.

Turn 1545 ("In Denmark, Christmas is on the twenty-fourth of December, not twenty-fifth.")
waited while a Researcher board turn and Pop's pet activity filled the primary, and kept
paying voice budgets after its hand-off. Turn 1895 ("Turn off the TV and also set the kids'
nightlight to 20%.") sat 12 s on a stalled primary and handed off before any fallback.
"""

import asyncio
import json
from time import monotonic, perf_counter
import unittest
from unittest.mock import patch

import httpx

from biflok import hold, interactive, llm
from biflok.config import Backend, Settings

TURN_1545 = "In Denmark, Christmas is on the twenty-fourth of December, not twenty-fifth."
TURN_1895 = "Turn off the TV and also set the kids' nightlight to 20%."


def settings(fallback_url: str = "http://fallback.test/v1", **extra) -> Settings:
    return Settings(api_key="fixture",
                    primary=Backend(url="http://primary.test/v1", model="p", max_streams=3),
                    fallback=Backend(url=fallback_url, model="f"), **extra)


def sse(*chunks: dict, done: bool = True) -> bytes:
    body = b"".join(b"data: " + json.dumps(chunk).encode() + b"\n\n" for chunk in chunks)
    return body + (b"data: [DONE]\n\n" if done else b"")


def text_chunk(text: str, finish: str | None = None) -> dict:
    return {"choices": [{"delta": {"content": text}, "finish_reason": finish}]}


class Fresh(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        llm.resting.clear()
        self.addCleanup(llm.resting.clear)
        self.gate = llm.InteractiveGate()
        patcher = patch.object(llm, "interactive_gate", self.gate)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name, value in (("RETRY_PAUSE_SECONDS", 0), ("GATE_POLL_SECONDS", .01),
                            ("INTERACTIVE_LINGER_SECONDS", 0)):
            each = patch.object(llm, name, value)
            each.start()
            self.addCleanup(each.stop)
        llm._no_stream_usage.clear()
        self.addCleanup(llm._no_stream_usage.clear)
        self.spans: list[tuple[str, str]] = []

    def record(self, stage: str, started: float, outcome: str) -> None:
        self.spans.append((stage, outcome))


class GateTests(Fresh):
    async def test_background_work_waits_for_the_live_turn(self):
        live = asyncio.Event()

        async def turn():
            with self.gate.turn():
                live.set()
                await asyncio.sleep(.2)

        task = asyncio.create_task(turn())
        await live.wait()
        with llm.in_background():
            waited = await self.gate.idle(max_wait=5)
        await task
        self.assertGreaterEqual(waited, .15)
        self.assertLess(waited, 2)

    async def test_a_turn_that_outlasts_the_wait_lets_each_request_go_on_after_its_own_wait(self):
        with self.gate.turn():
            self.assertGreaterEqual(await self.gate.idle(max_wait=.1), .1)
            # The escape is per request: the next one waits again instead of latching open.
            self.assertGreaterEqual(await self.gate.idle(max_wait=.1), .1)
        self.assertFalse(self.gate.busy())
        self.assertLess(await self.gate.idle(max_wait=.1), .05)

    async def test_background_work_awaited_inside_a_turn_does_not_wait_for_that_turn(self):
        # hive.automation.dry_run runs runner.run_instruction inside the chat turn; its
        # model calls waited 20 s for the very turn that was waiting on them.
        @llm.background_work
        async def dry_run():
            return llm.is_background(), await llm.yield_to_turns()

        async def work():
            began = monotonic()
            result = await dry_run()
            return result, monotonic() - began

        with patch.object(llm, "BACKGROUND_MAX_WAIT_SECONDS", 5):
            (background, overdue), took = await self.gate.during(work())
        self.assertEqual((background, overdue), (False, False))
        self.assertLess(took, .1)

    async def test_a_task_a_turn_started_is_background_again_once_the_turn_ends(self):
        release = asyncio.Event()

        @llm.background_work
        async def voice_card():
            await release.wait()
            return llm.is_background()

        with self.gate.turn():
            task = asyncio.create_task(voice_card())
            await asyncio.sleep(0)
        release.set()
        self.assertTrue(await task)

    async def test_interactive_calls_never_wait(self):
        calls: list[float] = []

        def handler(request):
            calls.append(monotonic())
            return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

        backend = Backend(url="http://primary.test/v1", model="p")
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with self.gate.turn():
                began = monotonic()
                await llm.complete(client, backend, [{"role": "user", "content": TURN_1545}], 5)
        self.assertLess(calls[0] - began, .1)

    async def test_a_bee_request_starts_only_after_the_turn_ends(self):
        # Turn 1545: Researcher's board turn kept the primary while the room waited.
        sent: list[float] = []
        ended: list[float] = []

        def handler(request):
            sent.append(monotonic())
            return httpx.Response(200, json={"choices": [{"message": {"content": "board post"}}]})

        backend = Backend(url="http://primary.test/v1", model="p")

        async def turn():
            with self.gate.turn():
                await asyncio.sleep(.2)
            ended.append(monotonic())

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            task = asyncio.create_task(turn())
            await asyncio.sleep(0)
            with llm.in_background():
                await llm.complete(client, backend, [{"role": "user", "content": "board turn"}], 5)
            await task
        self.assertGreaterEqual(sent[0], ended[0])

    async def test_another_process_with_a_live_turn_holds_back_the_worker(self):
        state = {"busy": True}

        async def remote():
            return state["busy"]

        self.gate.remote = remote
        with patch.object(llm, "REMOTE_CACHE_SECONDS", 0):
            waiter = asyncio.create_task(self.gate.idle(max_wait=5))
            await asyncio.sleep(.1)
            self.assertFalse(waiter.done())
            state["busy"] = False
            self.assertLess(await asyncio.wait_for(waiter, 2), 2)

    async def test_a_broken_remote_signal_never_stops_background_work(self):
        async def remote():
            raise OSError("database gone")

        self.gate.remote = remote
        self.assertLess(await self.gate.idle(max_wait=1), .1)


class SlotShareTests(Fresh):
    async def test_background_work_leaves_one_slot_for_a_turn(self):
        slots = llm.EndpointSlots(3)
        await slots.acquire(background=True)
        await slots.acquire(background=True)
        third = asyncio.create_task(slots.acquire(background=True))
        await asyncio.sleep(.05)
        self.assertFalse(third.done())
        # A person's turn still gets the slot held back for it.
        await asyncio.wait_for(slots.acquire(), .5)
        slots.release(background=True)
        await asyncio.wait_for(third, .5)
        self.assertEqual((slots.in_use, slots.background_in_use), (3, 2))

    async def test_a_live_turn_lets_no_background_work_start(self):
        slots = llm.EndpointSlots(3)
        with self.gate.turn():
            bee = asyncio.create_task(slots.acquire(background=True))
            await asyncio.sleep(.05)
            self.assertFalse(bee.done())
        await asyncio.wait_for(bee, .5)

    async def test_a_stall_keeps_background_work_out_after_the_turn(self):
        with self.gate.turn():
            llm.failed(settings().primary, llm.ModelError(llm.STALLED, retryable=True))
        self.assertTrue(self.gate.busy())
        self.assertGreater(self.gate.linger_until - monotonic(), llm.STALL_QUIET_SECONDS - 5)

    async def test_a_bees_own_failure_does_not_stop_the_other_bees(self):
        with llm.in_background():
            llm.failed(settings().primary, llm.ModelError(llm.STALLED, retryable=True))
        self.assertFalse(self.gate.busy())


class FallbackProbeTests(Fresh):
    async def probe(self, handler):
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await llm.probe_fallback(client, settings())

    async def test_a_machine_that_is_gone_is_skipped_until_it_is_back(self):
        def gone(request):
            raise httpx.ConnectError("no route", request=request)

        self.assertFalse(await self.probe(gone))
        self.assertEqual([role for role, _, _ in llm.attempt_order(settings())], ["model.primary", llm.RETRY])

    async def test_a_machine_that_answers_is_used(self):
        self.assertTrue(await self.probe(lambda request: httpx.Response(200, json={"data": []})))
        self.assertIn("model.fallback", [role for role, _, _ in llm.attempt_order(settings())])


class RoomPatienceTests(Fresh):
    def setUp(self):
        super().setUp()
        token = llm.turn_activity.set(hold.Activity(request=TURN_1895, voice=True))
        self.addCleanup(llm.turn_activity.reset, token)

    def test_the_last_attempt_gets_what_is_left_of_twelve_seconds(self):
        now = perf_counter()
        self.assertEqual(llm.first_chunk_wait(now, last=False), llm.FIRST_CHUNK_SECONDS)
        self.assertAlmostEqual(llm.first_chunk_wait(now - 4, last=False), 8, delta=.1)
        self.assertAlmostEqual(llm.first_chunk_wait(now - 1, last=True), 11, delta=.1)

    def test_no_attempt_starts_once_the_room_has_waited_long_enough(self):
        self.assertFalse(llm.voice_gave_up(perf_counter() - 4))
        self.assertTrue(llm.voice_gave_up(perf_counter() - 8))

    async def test_a_single_stream_endpoint_still_serves_background_work(self):
        slots = llm.EndpointSlots(1)
        await asyncio.wait_for(slots.acquire(background=True), .5)

    async def test_a_single_stream_endpoint_starts_no_background_work_while_a_turn_is_live(self):
        # A bee took the only slot while a turn waited; the classifier's 0.4 s wait failed.
        slots = llm.EndpointSlots(1)
        with patch.object(llm, "BACKGROUND_MAX_WAIT_SECONDS", 5):
            with self.gate.turn():
                bee = asyncio.create_task(slots.acquire(background=True))
                await asyncio.sleep(.05)
                self.assertFalse(bee.done())
                self.assertEqual(slots.in_use, 0)
            await asyncio.wait_for(bee, .5)
        self.assertEqual(slots.background_in_use, 1)

    async def test_a_single_stream_endpoint_lets_background_work_on_after_its_full_wait(self):
        slots = llm.EndpointSlots(1)
        with self.gate.turn():
            await asyncio.wait_for(slots.acquire(background=True, overdue=True), .5)
            slots.release(background=True)
            with patch.object(llm, "BACKGROUND_MAX_WAIT_SECONDS", .1):
                began = monotonic()
                await asyncio.wait_for(slots.acquire(background=True), 1)
                self.assertGreaterEqual(monotonic() - began, .1)

    async def test_the_worker_keeps_a_single_stream_free_for_a_turn_in_the_api(self):
        state = {"busy": True}

        async def remote():
            return state["busy"]

        self.gate.remote = remote
        slots = llm.EndpointSlots(1)
        with patch.object(llm, "REMOTE_CACHE_SECONDS", 0), \
                patch.object(llm, "BACKGROUND_MAX_WAIT_SECONDS", 5):
            bee = asyncio.create_task(slots.acquire(background=True))
            await asyncio.sleep(.05)
            self.assertFalse(bee.done())
            state["busy"] = False
            await asyncio.wait_for(bee, .5)


class RunnerConcurrencyTests(Fresh):
    async def test_the_dispatcher_starts_one_run_while_a_turn_is_live(self):
        from biflok.hive.runner import RunnerDispatcher

        dispatcher = RunnerDispatcher(state=None, concurrency=2)
        gate = asyncio.Event()

        async def process(*_):
            await gate.wait()

        dispatcher._process = process
        for occurrence in range(3):
            dispatcher.enqueue_automation(occurrence, None)
        with self.gate.turn():
            dispatcher.pump()
        self.assertEqual(len(dispatcher.running), 1)
        dispatcher.pump()
        self.assertEqual(len(dispatcher.running), 2)
        gate.set()
        await dispatcher.drain()


class PatienceTests(Fresh):
    def test_attempts_after_a_hand_off_get_the_patient_budget(self):
        # Turn 1545 spent 12/9/12 s attempts after the room was told it would hear back.
        ready = settings(attempt_timeout=12, fallback_attempt_timeout=9,
                         text_attempt_timeout=30, text_fallback_attempt_timeout=25)
        activity = hold.Activity(request=TURN_1545, voice=True)
        token = llm.turn_activity.set(activity)
        self.addCleanup(llm.turn_activity.reset, token)
        self.assertEqual((llm.backend_timeout(ready, "model.primary"),
                          llm.backend_timeout(ready, "model.fallback")), (12, 9))
        self.assertEqual(llm.first_chunk_seconds(), llm.FIRST_CHUNK_SECONDS)
        activity.handed_off = True
        self.assertEqual((llm.backend_timeout(ready, "model.primary"),
                          llm.backend_timeout(ready, "model.fallback")), (30, 25))
        self.assertIsNone(llm.first_chunk_seconds())

    def test_typed_turns_have_no_watchdog(self):
        token = llm.turn_activity.set(hold.Activity(request="hi", voice=False))
        self.addCleanup(llm.turn_activity.reset, token)
        self.assertIsNone(llm.first_chunk_seconds())


class AttemptOrderTests(unittest.TestCase):
    def setUp(self):
        llm.resting.clear()
        self.addCleanup(llm.resting.clear)

    def test_a_fallback_on_the_primarys_server_is_skipped_but_the_retry_stays(self):
        order = llm.attempt_order(settings(fallback_url="http://primary.test/v1/"))
        self.assertEqual([role for role, _, _ in order], ["model.primary", llm.RETRY])

    def test_a_fallback_elsewhere_is_kept(self):
        order = llm.attempt_order(settings())
        self.assertEqual([role for role, _, _ in order], ["model.primary", "model.fallback", llm.RETRY])


class WatchdogTests(Fresh):
    def setUp(self):
        super().setUp()
        watchdog = patch.object(llm, "FIRST_CHUNK_SECONDS", .2)
        watchdog.start()
        self.addCleanup(watchdog.stop)
        self.activity = hold.Activity(request=TURN_1895, voice=True)
        token = llm.turn_activity.set(self.activity)
        self.addCleanup(llm.turn_activity.reset, token)

    def handler(self, primary_body):
        calls: list[str] = []

        def handle(request):
            calls.append(request.url.host)
            if request.url.host == "primary.test":
                return httpx.Response(200, content=primary_body())
            return httpx.Response(200, content=sse(text_chunk("Done, TV off and nightlight at 20%.", "stop")))
        return handle, calls

    async def run_stream(self, handle):
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            return [part async for part in llm.stream_answer_tools(
                client, settings(attempt_timeout=12, fallback_attempt_timeout=9),
                [{"role": "user", "content": TURN_1895}], [], self.record)]

    async def test_a_stalled_voice_stream_fails_over_long_before_its_budget(self):
        async def stalled():
            await asyncio.sleep(5)
            yield sse(text_chunk("late", "stop"))

        handle, calls = self.handler(stalled)
        began = monotonic()
        parts = await self.run_stream(handle)
        self.assertLess(monotonic() - began, 2)
        self.assertEqual(calls, ["primary.test", "fallback.test"])
        self.assertIn(("text", "Done, TV off and nightlight at 20%."), parts)
        self.assertIn(("model.primary", llm.STALLED), self.spans)
        self.assertIn(("model.fallback", "ok"), self.spans)

    async def test_the_last_attempt_is_let_to_finish(self):
        """22 Dec 2026: three attempts of four seconds each, and then "I couldn't answer that"."""
        seen = []

        async def slow():
            await asyncio.sleep(.4)
            yield sse(text_chunk("It is locked.", "stop"))

        def handle(request):
            seen.append(request.url.host)
            return httpx.Response(200, content=slow())

        parts = await self.run_stream(handle)
        self.assertEqual(seen, ["primary.test", "fallback.test", "primary.test"])
        self.assertIn(("text", "It is locked."), parts)

    async def test_reasoning_keeps_a_slow_reply_alive(self):
        async def thinking():
            yield sse({"choices": [{"delta": {"reasoning_content": "The TV is media_player.tv"}}]}, done=False)
            await asyncio.sleep(.4)
            yield sse(text_chunk("Done.", "stop"))

        handle, calls = self.handler(thinking)
        parts = await self.run_stream(handle)
        self.assertEqual(calls, ["primary.test"])
        # The reasoning is never said.
        self.assertEqual([value for kind, value in parts if kind == "text"], ["Done."])

    async def test_no_watchdog_after_the_hand_off(self):
        self.activity.handed_off = True

        async def slow():
            await asyncio.sleep(.4)
            yield sse(text_chunk("Done.", "stop"))

        handle, calls = self.handler(slow)
        await self.run_stream(handle)
        self.assertEqual(calls, ["primary.test"])


class TelemetryTests(Fresh):
    async def test_first_chunk_first_text_and_liveness_are_marked(self):
        activity = hold.Activity(request=TURN_1545, voice=False)
        token = llm.turn_activity.set(activity)
        self.addCleanup(llm.turn_activity.reset, token)
        body = sse({"choices": [{"delta": {"reasoning": "thinking"}}]}, text_chunk("Noted, "),
                   text_chunk("the twenty-fourth.", "stop"))
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=body))) as c:
            parts = [part async for part in llm.stream_answer_tools(
                c, settings(), [{"role": "user", "content": TURN_1545}], [], self.record)]
        self.assertEqual("".join(value for kind, value in parts if kind == "text"), "Noted, the twenty-fourth.")
        stages = [stage for stage, _ in self.spans]
        self.assertLess(stages.index("model.first_chunk"), stages.index("model.first_text"))
        self.assertIsNotNone(activity.model_alive_at)

    async def test_a_tool_round_is_alive_and_still_yields_its_calls(self):
        activity = hold.Activity(request=TURN_1895, voice=False)
        token = llm.turn_activity.set(activity)
        self.addCleanup(llm.turn_activity.reset, token)
        body = sse({"choices": [{"delta": {"tool_calls": [
            {"index": 0, "id": "c1", "function": {"name": "ha_turn_off", "arguments": "{}"}}]}}]},
            text_chunk("Turning it off.", "tool_calls"))
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=body))) as c:
            parts = [part async for part in llm.stream_answer_tools(
                c, settings(), [{"role": "user", "content": TURN_1895}], [], self.record)]
        self.assertEqual(parts[-1][0], "tools")
        self.assertIsNotNone(activity.model_alive_at)

    async def test_the_servers_usage_replaces_the_estimate(self):
        seen: list[dict] = []
        body = sse(text_chunk("Noted.", "stop"),
                   {"choices": [], "usage": {"prompt_tokens": 5120, "completion_tokens": 3,
                                             "prompt_tokens_details": {"cached_tokens": 4096}}})

        def handler(request):
            seen.append(json.loads(request.content))
            return httpx.Response(200, content=body)

        recorded: list[dict] = []
        meters: list[llm.Meter] = []
        original = llm.Meter.counted

        def counted(meter, counts):
            meters.append(meter)
            original(meter, counts)

        with patch.object(llm.usage, "record_call", lambda *a, **k: recorded.append(k)), \
                patch.object(llm.Meter, "counted", counted):
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                parts = [p async for p in llm.stream_backend(
                    client, Backend(url="http://primary.test/v1", model="p"),
                    [{"role": "user", "content": TURN_1545}], 5)]
        self.assertEqual(parts, ["Noted."])
        self.assertEqual(seen[0]["stream_options"], {"include_usage": True})
        self.assertEqual((recorded[0]["prompt_tokens"], recorded[0]["completion_tokens"], recorded[0]["estimated"]),
                         (5120, 3, False))
        self.assertEqual(meters[0].cached, 4096)

    async def test_a_server_without_usage_still_answers(self):
        body = sse(text_chunk("Noted.", "stop"))
        recorded: list[dict] = []
        with patch.object(llm.usage, "record_call", lambda *a, **k: recorded.append(k)):
            async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=body))) as c:
                parts = [p async for p in llm.stream_backend(
                    c, Backend(url="http://primary.test/v1", model="p"), [{"role": "user", "content": "hi"}], 5)]
        self.assertEqual(parts, ["Noted."])
        self.assertTrue(recorded[0]["estimated"])

    async def test_a_server_that_refuses_stream_options_is_asked_plainly(self):
        seen: list[dict] = []

        def handler(request):
            payload = json.loads(request.content)
            seen.append(payload)
            if "stream_options" in payload:
                return httpx.Response(400, json={"error": "unknown field stream_options"})
            return httpx.Response(200, content=sse(text_chunk("Noted.", "stop")))

        backend = Backend(url="http://primary.test/v1", model="p")
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            for _ in range(2):
                parts = [p async for p in llm.stream_backend(client, backend, [{"role": "user", "content": "hi"}], 5)]
                self.assertEqual(parts, ["Noted."])
        self.assertEqual(["stream_options" in each for each in seen], [True, False, False])

    async def test_any_other_bad_request_is_not_sent_twice(self):
        seen: list[dict] = []

        def handler(request):
            seen.append(json.loads(request.content))
            return httpx.Response(400, json={"error": "context length exceeded"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with self.assertRaises(llm.ModelError) as raised:
                [p async for p in llm.stream_backend(
                    client, Backend(url="http://primary.test/v1", model="p"), [{"role": "user", "content": "hi"}], 5)]
        self.assertEqual(raised.exception.reason, "upstream_400")
        self.assertEqual(len(seen), 1)
        self.assertNotIn("http://primary.test/v1", llm._no_stream_usage)


class FakeConnection:
    def __init__(self, log: list[str], held: dict):
        self.log, self.held = log, held

    async def execution_options(self, **options):
        self.log.append(f"options:{options['isolation_level']}")
        return self

    async def execute(self, statement, params=None):
        sql = str(statement)
        if self.held.get("dead") and self.held.get("dead") is self:
            raise OSError("server closed the connection")
        if "unlock_shared" in sql:
            self.held["count"] -= 1
            self.log.append("unlock")
        elif "lock_shared" in sql:
            self.held["count"] += 1
            self.log.append("lock")

    async def scalar(self, statement, params):
        return self.held["count"] > 0

    async def close(self):
        self.log.append("close")

    async def invalidate(self):
        self.log.append("invalidate")

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return None


class FakeEngine:
    def __init__(self):
        self.log: list[str] = []
        self.held = {"count": 0}

    def connect(self):
        connection = FakeConnection(self.log, self.held)

        class Awaitable:
            def __await__(self_inner):
                async def made():
                    return connection
                return made().__await__()

            async def __aenter__(self_inner):
                return connection

            async def __aexit__(self_inner, *exc):
                return None
        return Awaitable()


class SignalTests(Fresh):
    async def test_the_api_holds_the_lock_while_a_turn_is_live_and_the_worker_sees_it(self):
        engine = FakeEngine()
        publisher = interactive.Publisher(engine, self.gate)
        worker = llm.InteractiveGate()
        worker.remote = interactive.probe(engine)
        with patch.object(llm, "REMOTE_CACHE_SECONDS", 0):
            await publisher.step()
            self.assertFalse(await worker.refresh())
            with self.gate.turn():
                await publisher.step()
                self.assertTrue(publisher.holding)
                self.assertTrue(await worker.refresh())
            await publisher.step()
            self.assertFalse(publisher.holding)
            self.assertFalse(await worker.refresh())
        self.assertEqual(engine.log, ["options:AUTOCOMMIT", "lock", "unlock", "close"])

    async def test_a_lock_connection_that_dies_mid_turn_is_replaced(self):
        engine = FakeEngine()
        publisher = interactive.Publisher(engine, self.gate)
        with patch.object(interactive, "KEEPALIVE_SECONDS", 0), self.gate.turn():
            await publisher.step()
            first = publisher.connection
            # The server dropped the connection and the lock with it.
            engine.held["dead"] = first
            engine.held["count"] -= 1
            await publisher.step()
            self.assertTrue(publisher.holding)
            self.assertIsNot(publisher.connection, first)
            self.assertEqual(engine.held["count"], 1)
            second = publisher.connection
            await publisher.step()
            # A healthy connection answers its ping and keeps the lock.
            self.assertIs(publisher.connection, second)
        self.assertEqual(engine.log, ["options:AUTOCOMMIT", "lock", "invalidate", "close",
                                      "options:AUTOCOMMIT", "lock"])


class WorkerMarkTests(unittest.TestCase):
    def test_the_worker_mark_reaches_its_tasks_and_stays_in_the_worker(self):
        async def worker():
            interactive.watch_api(FakeEngine())

            async def bee():
                return llm.is_background(), llm._remote_probe.get() is not None
            return await asyncio.create_task(bee())

        self.assertEqual(asyncio.run(worker()), (True, True))
        self.assertFalse(llm.is_background())
        self.assertIsNone(llm._remote_probe.get())
