#!/usr/bin/env python3
"""Synthetic concurrency benchmark: the voice fast path beside a streamed model turn.

Run it from ``server/``:

    uv run python ../tools/benchmark_colony.py --slots 1 --warmup 10 --samples 100
    uv run python ../tools/benchmark_colony.py --slots 3 --warmup 10 --samples 100

What it measures, per the contract in ``biflok-redesign/specs/SOL-3-synthetic-baseline.md``:

* a light request answered by the deterministic fast path through the real
  ``POST /v1/converse`` route, whose latency ends at the verified reply the tool's own
  read-back of the lamp produced;
* a normal streamed foreground model turn through the same route, whose time to first
  token ends on the first non-empty answer ``delta`` of the answer phase;
* both of them on an idle endpoint and under background load: three 100 ms workers
  queued through the same model endpoint, each holding a model stream, the foreground
  starting once one worker reports that it holds a slot. Those workers use the server's
  existing slot accounting directly, so that mode is labelled ``legacy_slots``.

The fixture is the recognised adult ``fixture-resident`` over the room and light facts in
``biflok.tools.fixtures``. Everything is in process and synthetic: the model endpoint and
Home Assistant are ``httpx.MockTransport`` handlers, the store is an in-memory empty
stand-in, and the identity, ledger and Home Assistant boundaries are patched. A guard
refuses to build a real HTTP transport or to open an internet socket, so a code path that
tried to reach a real provider fails the run instead of touching it.

The endpoint's ``max_streams`` is ``--slots``. Above one stream the deployment offers a
plain turn its subagent tools, so the run prints the tools the foreground turn was
offered; the stub never calls one, and every sample must make exactly one model call and
answer with the same fixed text.

The ``colony`` mode stays pending: there is no scheduler in this build, so its
measurement is recorded as pending rather than simulated with stub timings.
"""

from __future__ import annotations

import argparse
import asyncio
from contextlib import asynccontextmanager, contextmanager, ExitStack
from dataclasses import dataclass, field
import json
import math
import os
import platform
import re
import socket
import statistics
import sys
import time
from types import SimpleNamespace
from typing import Any, AsyncIterator
from unittest.mock import patch

import httpx

from biflok import home_control, llm
from biflok.api import create_app
from biflok.bridge import BridgeCache, EntityState
from biflok.config import Backend, Settings
from biflok.identity import Principal
from biflok.routing.engine import Router
from biflok.settings_store import HomeAssistantSettings
from biflok.tools import fixtures
from biflok.tools.ledger import MemoryLedger
from biflok.tools.policy import Approvals

# A sample that takes longer than this has hung: the contract fails the run on it.
SAMPLE_DEADLINE_SECONDS = 5.0
# The synthetic model stream: a first answer token, then the rest of a terminal response.
FIRST_TOKEN_SECONDS = .020
TERMINAL_SECONDS = .080
# Each background worker holds one model stream for this long.
WORKER_HOLD_SECONDS = .100
WORKERS = 3
MODES = ("idle", "legacy_slots")
COHORTS = ("fastpath_light", "foreground_model")
# One deterministic reply, no tools, no provider text of any kind.
MODEL_REPLY = "Clouds look white because sunlight scatters evenly through their droplets."
QUESTION = "Why are clouds white?"
LIGHT_REQUEST = "Make the office cosier"
LIGHT_NAME = "Office Lamp"
# The confirmed change, as the fast path says it. The lead-in ("Done — ", "All set — ")
# and the contraction vary with the conversation's own confirmation count, so only the
# part that carries the verified level and colour is held to a fixed wording.
LIGHT_REPLY = re.compile(rf"{re.escape(LIGHT_NAME)}(?: is|'s) on at 20 percent, candlelight\.")
TARGET = "http://model.fixture/v1"
HA_URL = "https://ha.fixture"
RESIDENT = "fixture-resident"


class RealTransportReached(RuntimeError):
    """The benchmark was about to open a real connection instead of a synthetic one."""


@contextmanager
def no_real_transport():
    """Refuse any real HTTP transport or internet socket for as long as the run lasts."""

    def refuse(*_args, **_kwargs):
        raise RealTransportReached("the benchmark refused to build a real HTTP transport")

    def refuse_socket(*_args, **_kwargs):
        raise RealTransportReached("the benchmark refused to open a real network socket")

    real_connect = socket.socket.connect

    def connect(sock, address):
        if sock.family in {socket.AF_INET, socket.AF_INET6}:
            raise RealTransportReached(f"the benchmark refused a network connection to {address}")
        return real_connect(sock, address)

    with patch.object(httpx.AsyncHTTPTransport, "__init__", refuse), \
            patch.object(httpx.HTTPTransport, "__init__", refuse), \
            patch.object(socket.socket, "connect", connect), \
            patch.object(socket, "create_connection", refuse_socket):
        yield


def scrubbed_environment() -> int:
    """Drop inherited application settings so the run depends only on this file's fixtures."""
    prefixes = ("BIFLOK_",)
    removed = [name for name in os.environ if name.startswith(prefixes)]
    for name in removed:
        del os.environ[name]
    return len(removed)


class StreamingASGITransport(httpx.AsyncBaseTransport):
    """Serve an ASGI app in process, yielding each body chunk as the app writes it.

    httpx's own ASGITransport joins the whole body before answering, which hides when a
    streamed event was actually written. This one passes one chunk at a time with
    backpressure, so the first ``delta`` of an answer can be timed where it happens.
    """

    def __init__(self, app) -> None:
        self.app = app

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": request.method,
            "headers": [(name.lower(), value) for name, value in request.headers.raw],
            "scheme": request.url.scheme,
            "path": request.url.path,
            "raw_path": request.url.raw_path.split(b"?")[0],
            "query_string": request.url.query,
            "server": (request.url.host, request.url.port),
            "client": ("127.0.0.1", 123),
            "root_path": "",
        }
        body: asyncio.Queue = asyncio.Queue()
        chunks: asyncio.Queue = asyncio.Queue(maxsize=1)
        started = asyncio.Event()
        disconnected = asyncio.Event()
        state: dict[str, Any] = {"status": None, "headers": None, "error": None}
        request_complete = False

        async def receive() -> dict[str, Any]:
            nonlocal request_complete
            if request_complete:
                await disconnected.wait()
                return {"type": "http.disconnect"}
            request_complete = True
            return {"type": "http.request", "body": await body.get(), "more_body": False}

        async def send(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                state["status"] = message["status"]
                state["headers"] = [(name.decode(), value.decode()) for name, value in message["headers"]]
                started.set()
            elif message["type"] == "http.response.body":
                if payload := message.get("body", b""):
                    await chunks.put(payload)
                if not message.get("more_body", False):
                    await chunks.put(None)

        async def run() -> None:
            try:
                await self.app(scope, receive, send)
            except BaseException as error:  # noqa: BLE001 - handed to the reader, as httpx does
                if not started.is_set():
                    state["error"] = error
                    started.set()
                    return
                while not chunks.empty():
                    chunks.get_nowait()
                await chunks.put(error)

        stream = _ResponseStream(chunks, disconnected)
        stream.task = asyncio.create_task(run())
        await body.put(await request.aread())
        await started.wait()
        if (error := state["error"]) is not None:
            stream.task.cancel()
            raise error if isinstance(error, Exception) else RuntimeError(str(error))
        return httpx.Response(state["status"], headers=state["headers"], stream=stream)


class _ResponseStream(httpx.AsyncByteStream):
    """What the app has written so far, one chunk at a time."""

    task: asyncio.Task | None = None

    def __init__(self, chunks: asyncio.Queue, disconnected: asyncio.Event) -> None:
        self.chunks = chunks
        self.disconnected = disconnected

    async def __aiter__(self) -> AsyncIterator[bytes]:
        while True:
            item = await self.chunks.get()
            if item is None:
                return
            if isinstance(item, BaseException):
                raise item
            yield item

    async def aclose(self) -> None:
        self.disconnected.set()
        if self.task is not None and not self.task.done():
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)


class EmptyResult:
    """Every read of the synthetic store answers like an empty Postgres result."""

    rowcount = 0

    def mappings(self):
        return self

    def scalars(self):
        return self

    def first(self):
        return None

    def one_or_none(self):
        return None

    def all(self):
        return []

    def scalar(self):
        return None

    def __iter__(self):
        return iter(())


class Store:
    """A synthetic, empty stand-in for the household store: one settings row, nothing else."""

    def __init__(self) -> None:
        self.rows = {home_control.KEY: {"control": {"enabled": True, "mode": "all"}}}
        self.reads = 0
        self.writes = 0

    def connection(self):
        store = self

        async def scalar(query, parameters=None):
            store.reads += 1
            if "settings" not in str(query).lower():
                return None
            return store.rows.get((parameters or {}).get("key"))

        async def execute(query, parameters=None):
            store.reads += 1
            if str(query).lstrip().lower().startswith(("insert", "update", "delete")):
                store.writes += 1
            return EmptyResult()

        return SimpleNamespace(scalar=scalar, execute=execute)

    @asynccontextmanager
    async def connect(self):
        yield self.connection()

    @asynccontextmanager
    async def begin(self):
        yield self.connection()

    async def scalar(self, query, parameters=None):
        return await self.connection().scalar(query, parameters)

    async def execute(self, query, parameters=None):
        return await self.connection().execute(query, parameters)

    async def dispose(self):
        return None


def lamp_row(state: str = "on", brightness: int = 255, kelvin: int = 2700) -> dict[str, Any]:
    """The fixture lamp's state row, built from ``biflok.tools.fixtures``' own light facts."""
    attributes = dict(fixtures.LIGHT_ROWS[fixtures.LIGHT])
    attributes.update(friendly_name=LIGHT_NAME, brightness=brightness, color_temp_kelvin=kelvin)
    return {"entity_id": fixtures.LIGHT, "state": state, "attributes": attributes}


class SyntheticHomeAssistant:
    """The Home Assistant REST boundary, answered in memory.

    Only the four calls a light change makes are served: the entity list, one entity's
    state, the service call and the area template. A service call is the only thing that
    moves the lamp, so a confirming reply is a write that really happened.
    """

    def __init__(self) -> None:
        self.rows = {fixtures.LIGHT: lamp_row()}
        self.service_calls = 0
        self.clients: list[httpx.AsyncClient] = []

    def reset_light(self) -> None:
        """Put the lamp back the way the fixtures describe it, before every sample."""
        self.rows[fixtures.LIGHT] = lamp_row()

    def client(self) -> httpx.AsyncClient:
        handle = httpx.AsyncClient(base_url=HA_URL, transport=httpx.MockTransport(self.handle))
        self.clients.append(handle)
        return handle

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/states":
            return httpx.Response(200, json=list(self.rows.values()))
        if path.startswith("/api/states/"):
            row = self.rows.get(path.removeprefix("/api/states/"))
            return httpx.Response(200, json=row) if row is not None else httpx.Response(404, json={})
        if path.startswith("/api/services/"):
            self.service_calls += 1
            data = json.loads(request.content or b"{}")
            row = self.rows.get(str(data.get("entity_id")))
            if row is None:
                return httpx.Response(400, json={"error": "unknown entity"})
            row["state"] = "off" if path.endswith("/turn_off") else "on"
            attributes = row["attributes"]
            if "brightness_pct" in data:
                attributes["brightness"] = round(float(data["brightness_pct"]) * 255 / 100)
            if "color_temp_kelvin" in data:
                attributes["color_temp_kelvin"] = int(data["color_temp_kelvin"])
            return httpx.Response(200, json=[row])
        if path == "/api/template":
            return httpx.Response(200, text="{}")
        return httpx.Response(404, json={})


class SyntheticModel:
    """The single model endpoint: one deterministic streaming answer, never a tool call.

    Every stream is counted while it is open, which is how peak concurrency is measured,
    and the first request of a sample is stamped, which is how the wait for a slot is
    told apart from the model's own time.
    """

    def __init__(self) -> None:
        self.requests = 0
        self.open = 0
        self.peak = 0
        self.bodies: list[dict[str, Any]] = []
        self.first_call_ns: int | None = None

    def reset(self) -> None:
        """Start a sample's model window: nothing counted yet, nothing left open."""
        self.peak = self.open
        self.first_call_ns = None
        self.bodies.clear()

    async def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests += 1
        self.open += 1
        self.peak = max(self.peak, self.open)
        if self.first_call_ns is None:
            self.first_call_ns = time.perf_counter_ns()
        self.bodies.append(json.loads(request.content))
        return httpx.Response(200, stream=ModelStream(self), headers={"Content-Type": "text/event-stream"})


class ModelStream(httpx.AsyncByteStream):
    """One held model stream: a first token after 20 ms, a terminal response 80 ms later."""

    def __init__(self, model: "SyntheticModel") -> None:
        self.model = model
        self.released = False
        self.spoken = False

    def release(self) -> None:
        if not self.released:
            self.released = True
            self.model.open -= 1

    async def __aiter__(self) -> AsyncIterator[bytes]:
        try:
            if self.spoken:
                return
            self.spoken = True
            words = MODEL_REPLY.split(" ")
            await asyncio.sleep(FIRST_TOKEN_SECONDS)
            yield chunk({"choices": [{"delta": {"content": words[0] + " "}}]})
            await asyncio.sleep(TERMINAL_SECONDS)
            yield chunk({"choices": [{"delta": {"content": " ".join(words[1:])},
                                      "finish_reason": "stop"}]})
            yield b"data: [DONE]\n\n"
        finally:
            self.release()

    async def aclose(self) -> None:
        self.release()


def chunk(payload: dict[str, Any]) -> bytes:
    return ("data: " + json.dumps(payload) + "\n\n").encode()


@dataclass
class Sample:
    """One measured request, in nanoseconds from the moment it was submitted."""

    latency: int | None = None
    ttft: int | None = None
    progress: int | None = None
    terminal: int | None = None
    background_wait: int | None = None
    tools_offered: int = 0
    peak_streams: int = 0
    peak_slots: int = 0
    timeout: bool = False
    leaked: int = 0
    failure: str | None = None


@dataclass
class Cohort:
    """A named group of samples, kept apart by request kind and by load mode."""

    name: str
    mode: str
    samples: list[Sample] = field(default_factory=list)

    @property
    def where(self) -> str:
        return f"{self.name}/{self.mode}"


class SlotProbe:
    """Read the endpoint's own slot accounting, so the peak and any leak are what it saw."""

    def __init__(self, stack: ExitStack) -> None:
        self.peak = 0
        original = llm.EndpointSlots.acquire
        probe = self

        async def acquire(slots) -> None:
            await original(slots)
            probe.peak = max(probe.peak, slots.in_use)

        patcher = patch.object(llm.EndpointSlots, "acquire", acquire)
        patcher.start()
        stack.callback(patcher.stop)

    def reset(self) -> None:
        self.peak = 0


class Benchmark:
    """One run: the fixture app, the synthetic boundaries and the patches that hold them."""

    def __init__(self, slots: int) -> None:
        self.slots = slots
        self.store = Store()
        self.home = SyntheticHomeAssistant()
        self.model = SyntheticModel()
        self.spans: list[dict[str, Any]] = []
        self.principal = Principal(RESIDENT, "verified", "ha_user", kind="adult")
        self.settings = Settings(
            api_key="fixture",
            primary=Backend(url=TARGET, model="fixture-model", max_streams=slots),
            fast_path_mode="active",
        )
        self.app = create_app(self.settings)
        self.api: httpx.AsyncClient | None = None
        self.provider: httpx.AsyncClient | None = None
        self.probe: SlotProbe | None = None
        self.held = asyncio.Event()
        self.workers = 0
        self.offered: list[str] = []

    async def open(self, stack: ExitStack) -> None:
        state = self.app.state
        state.settings = self.settings
        state.router = Router(fixtures.FixtureProviders.catalog())
        # The room's spoken name reaches the fixture lamp, as the fast-path tests arrange it.
        state.router.catalog.areas["office"] = fixtures.LIGHT
        state.router.catalog.entities["office lamp"] = fixtures.LIGHT
        state.home_light_aliases = {"office": fixtures.LIGHT, "office lamp": fixtures.LIGHT}
        state.bridge = BridgeCache()
        state.bridge.snapshots["fixture"] = (object(), {fixtures.LIGHT: EntityState(state="on")})
        state.db = self.store
        state.secret_box = None
        state.approvals = Approvals(b"fixture")
        state.configured_tools = []
        state.tool_confirmations = {}
        self.provider = httpx.AsyncClient(transport=httpx.MockTransport(self.model.handle))
        state.client = self.provider
        self.probe = SlotProbe(stack)

        async def save_trace(_engine, _turn, spans):
            self.spans = spans
            return 1

        stack.enter_context(patch("biflok.identity.resolve", return_value=self.principal))
        stack.enter_context(patch("biflok.db.active_config",
                                  return_value={"id": 1, "system_prompt": "Speak briefly."}))
        stack.enter_context(patch("biflok.db.save_trace", side_effect=save_trace))
        stack.enter_context(patch("biflok.pipeline.PostgresLedger", return_value=MemoryLedger()))
        stack.enter_context(patch("biflok.home_control.home_assistant_from_value",
                                  return_value=HomeAssistantSettings(url=HA_URL, token="fixture")))
        stack.enter_context(patch("biflok.home_control.client_for",
                                  side_effect=lambda _settings: self.home.client()))
        self.api = httpx.AsyncClient(
            transport=StreamingASGITransport(self.app), base_url="http://biflok.test",
            headers={"Authorization": "Bearer fixture"},
        )

    async def close(self) -> None:
        for client in (self.api, self.provider, *self.home.clients):
            if client is not None:
                await client.aclose()

    def outcomes(self) -> list[tuple[str, str]]:
        return [(span["stage"], span["outcome"]) for span in self.spans]

    def slots_in_use(self) -> int:
        return llm.endpoint_slots(self.settings.primary).in_use

    async def light_request(self) -> Sample:
        """A light change through the route, timed to its verified reply."""
        self.home.reset_light()
        self.spans = []
        self.model.reset()
        sample = Sample(peak_slots=self.probe.peak, peak_streams=self.model.open)
        began = time.perf_counter_ns()
        try:
            async with asyncio.timeout(SAMPLE_DEADLINE_SECONDS):
                response = await self.api.post("/v1/converse",
                                               json={"text": LIGHT_REQUEST, "bridge_id": "fixture"})
        except TimeoutError:
            sample.timeout = True
            sample.failure = "the light request passed the sample deadline"
            return self.close_sample(sample)
        sample.latency = time.perf_counter_ns() - began
        try:
            body = response.json() if response.status_code == 200 else {}
        except ValueError:
            body = {}
        reply = body.get("text") if isinstance(body, dict) else None
        if self.model.bodies:
            sample.failure = "the fast-path light turn opened a model stream"
        elif response.status_code != 200:
            sample.failure = f"the light request answered HTTP {response.status_code}"
        elif not LIGHT_REPLY.search(reply or ""):
            sample.failure = f"the light reply {reply!r} did not confirm the change"
        elif self.home.rows[fixtures.LIGHT]["attributes"]["brightness"] != round(.2 * 255):
            sample.failure = "the light reply was not backed by the lamp's own state"
        elif ("route.fast.light.set", "applied") not in self.outcomes():
            sample.failure = f"the light turn took no deterministic fast route: {self.outcomes()}"
        return self.close_sample(sample)

    async def model_request(self) -> Sample:
        """A streamed foreground turn, timed to its first answer delta and its terminal event."""
        self.spans = []
        self.model.reset()
        sample = Sample(peak_slots=self.probe.peak, peak_streams=self.model.open)
        submitted = time.perf_counter_ns()
        kind: str | None = None
        said: list[str] = []
        try:
            async with asyncio.timeout(SAMPLE_DEADLINE_SECONDS):
                async with self.api.stream("POST", "/v1/converse", json={"text": QUESTION},
                                           headers={"Accept": "text/event-stream"}) as response:
                    if response.status_code != 200:
                        sample.failure = f"the streamed turn answered HTTP {response.status_code}"
                    async for line in response.aiter_lines():
                        if line.startswith("event: "):
                            kind = line.removeprefix("event: ").strip()
                            continue
                        if not line.startswith("data: "):
                            continue
                        event = json.loads(line.removeprefix("data: "))
                        now = time.perf_counter_ns() - submitted
                        if kind == "delta" and event.get("phase") == "progress":
                            sample.progress = sample.progress or now
                        elif kind == "delta" and event.get("text"):
                            said.append(str(event["text"]))
                            if sample.ttft is None:
                                sample.ttft = now
                                if self.model.first_call_ns is not None:
                                    sample.background_wait = self.model.first_call_ns - submitted
                        elif kind == "done":
                            sample.terminal = now
                        elif kind == "error":
                            sample.failure = f"the turn reported an error: {event}"
        except TimeoutError:
            sample.timeout = True
            sample.failure = "the streamed turn passed the sample deadline"
            return self.close_sample(sample)
        sample.latency = time.perf_counter_ns() - submitted
        if sample.failure is None and sample.terminal is None:
            sample.failure = "the turn lost its terminal result"
        elif sample.failure is None and sample.ttft is None:
            sample.failure = "the answer never started: no non-empty delta"
        elif sample.failure is None and len(self.model.bodies) != 1:
            sample.failure = f"the turn made {len(self.model.bodies)} model calls, not one"
        elif sample.failure is None and "".join(said) != MODEL_REPLY:
            sample.failure = f"the answer was {''.join(said)!r}, not the deterministic reply"
        if self.model.bodies:
            tools = self.model.bodies[0].get("tools") or ()
            sample.tools_offered = len(tools)
            self.offered = sorted(str(tool.get("function", {}).get("name")) for tool in tools)
        return self.close_sample(sample)

    def close_sample(self, sample: Sample) -> Sample:
        """Record what the endpoint's accounting and the model boundary saw for this request."""
        sample.peak_slots = max(sample.peak_slots, self.probe.peak, self.model.peak)
        sample.peak_streams = max(sample.peak_streams, self.model.peak)
        if sample.failure is None and self.slots_in_use() > self.workers:
            sample.failure = f"{self.slots_in_use()} model stream(s) stayed open past the request"
        return sample

    async def worker(self, index: int) -> None:
        """Hold one model stream through the endpoint's own slot accounting for 100 ms."""
        async with llm.endpoint_slots(self.settings.primary):
            if index == 0:
                self.held.set()
            await asyncio.sleep(WORKER_HOLD_SECONDS)

    async def sample(self, light: Cohort, model: Cohort, mode: str) -> None:
        """One sample: the light request, then the streamed turn, under this load mode."""
        self.probe.reset()
        self.workers = 0
        if mode == "idle":
            measured = [await self.light_request(), await self.model_request()]
        else:
            self.held = asyncio.Event()
            workers = [asyncio.create_task(self.worker(index)) for index in range(WORKERS)]
            self.workers = WORKERS
            try:
                await self.held.wait()
                measured = [await self.light_request(), await self.model_request()]
            finally:
                await asyncio.gather(*workers, return_exceptions=True)
                self.workers = 0
        # The background workers are gone, so any slot still held is a leak.
        leaked = self.slots_in_use()
        for sample in measured:
            sample.leaked = leaked
        light.samples.append(measured[0])
        model.samples.append(measured[1])

    async def run(self, warmup: int, samples: int) -> list[Cohort]:
        cohorts = {(name, mode): Cohort(name, mode) for mode in MODES for name in COHORTS}
        for index in range(warmup + samples):
            for mode in MODES:
                await self.sample(cohorts[("fastpath_light", mode)],
                                  cohorts[("foreground_model", mode)], mode)
            if index < warmup:
                for cohort in cohorts.values():
                    cohort.samples.clear()
        return list(cohorts.values())


def nearest_percentile(values: list[int], share: float) -> float:
    """The inclusive percentile: nearest rank, so the largest sample is the hundredth."""
    ordered = sorted(values)
    rank = max(1, math.ceil(share * len(ordered)))
    return ordered[rank - 1]


def summarise(samples: list[Sample], metric: str) -> tuple[int, float | None, float | None]:
    present = [value for value in (getattr(sample, metric) for sample in samples) if value is not None]
    if not present:
        return len(samples), None, None
    return len(present), statistics.median(present) / 1e6, nearest_percentile(present, .95) / 1e6


MEASURES = (
    ("fastpath_light", "latency", "verified reply"),
    ("foreground_model", "ttft", "first answer delta"),
    ("foreground_model", "progress", "first progress"),
    ("foreground_model", "terminal", "terminal event"),
    ("foreground_model", "latency", "stream closed"),
    ("foreground_model", "background_wait", "stream start"),
)


def table(cohorts: list[Cohort]) -> list[str]:
    by_mode = {(cohort.name, cohort.mode): cohort for cohort in cohorts}
    lines = [f"{'mode':<13}{'cohort':<18}{'metric':<18}{'n':>5}{'median_ms':>11}{'p95_ms':>9}   "
             f"{'measures':<18}{'peak_stream':>12}{'peak_slot':>10}{'timeouts':>9}{'leaked':>7}"]
    for mode in MODES:
        for cohort, metric, label in MEASURES:
            samples = by_mode[(cohort, mode)].samples
            count, median, p95 = summarise(samples, metric)
            cell = (f"{count:>5}{'unavailable':>20}" if median is None
                    else f"{count:>5}{median:>11.2f}{p95:>9.2f}")
            peak_streams = max((sample.peak_streams for sample in samples), default=0)
            peak_slots = max((sample.peak_slots for sample in samples), default=0)
            timeouts = sum(1 for sample in samples if sample.timeout)
            leaks = sum(1 for sample in samples if sample.leaked)
            lines.append(f"{mode:<13}{cohort:<18}{metric:<18}{cell}   {label:<18}"
                         f"{peak_streams:>12}{peak_slots:>10}{timeouts:>9}{leaks:>7}")
    return lines


def problems(cohorts: list[Cohort], slots: int) -> list[str]:
    found = []
    for cohort in cohorts:
        for sample in cohort.samples:
            if sample.timeout:
                found.append(f"{cohort.where}: a request passed the {SAMPLE_DEADLINE_SECONDS:.0f} s deadline")
            elif sample.failure:
                found.append(f"{cohort.where}: {sample.failure}")
            if max(sample.peak_streams, sample.peak_slots) > slots:
                found.append(f"{cohort.where}: peak {max(sample.peak_streams, sample.peak_slots)} "
                             f"exceeded {slots} slot(s)")
            if sample.leaked:
                found.append(f"{cohort.where}: {sample.leaked} slot(s) leaked")
    return found


async def measure(arguments: argparse.Namespace) -> tuple[list[Cohort], Benchmark]:
    with ExitStack() as stack:
        benchmark = Benchmark(arguments.slots)
        await benchmark.open(stack)
        try:
            cohorts = await benchmark.run(arguments.warmup, arguments.samples)
        finally:
            await benchmark.close()
        return cohorts, benchmark


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--slots", type=int, default=1, help="model streams one endpoint allows")
    parser.add_argument("--warmup", type=int, default=10, help="samples excluded before measuring")
    parser.add_argument("--samples", type=int, default=100, help="measured samples per cohort")
    arguments = parser.parse_args(argv)
    if arguments.slots < 1:
        parser.error("--slots must be at least 1")
    if arguments.warmup < 0 or arguments.samples < 1:
        parser.error("--warmup must not be negative and --samples must be positive")

    dropped = scrubbed_environment()
    print(f"synthetic concurrency benchmark: slots={arguments.slots} warmup={arguments.warmup} "
          f"samples={arguments.samples}")
    print(f"python {platform.python_version()} · {platform.system()} {platform.release()} · "
          f"httpx {httpx.__version__} · {dropped} inherited application setting(s) dropped")
    print("one process, serial samples, in-process fixtures: comparable only on an idle host")
    print("load = three 100 ms workers holding a model stream each on the same endpoint; "
          "the foreground starts once one of them reports it holds a slot, so background_wait "
          "is the wait for a slot there and only the turn's own work when idle")
    started = time.perf_counter()
    with no_real_transport():
        cohorts, benchmark = asyncio.run(measure(arguments))
    elapsed = time.perf_counter() - started

    print()
    for line in table(cohorts):
        print(line)
    print()
    total = sum(len(cohort.samples) for cohort in cohorts)
    print(f"tools offered to the foreground turn: {', '.join(benchmark.offered) or 'none'}")
    print(f"samples measured {total} in {elapsed:.1f} s; model streams opened "
          f"{benchmark.model.requests}; light service calls {benchmark.home.service_calls} on the "
          f"synthetic Home Assistant; store reads {benchmark.store.reads}, writes "
          f"{benchmark.store.writes}; light route confirmed by the fixture's own state")
    print("colony mode           pending: no scheduler exists in this build, so the "
          "measurement is recorded as pending, not simulated with stub timings")
    failures = problems(cohorts, arguments.slots)
    for failure in failures:
        print(f"FAILED {failure}")
    print("PASS" if not failures else f"FAIL ({len(failures)} problem(s))")
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
