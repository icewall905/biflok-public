"""Keep the part every voice question shares read by the model server.

Qwen's server reuses a prompt it has read only up to a point it kept near the end of an
earlier one, in blocks of 2,176 tokens. Two different questions part ways long before that,
so neither helps the other. Reading the shared part on its own, the tools every question is
offered and the system prompt after them, leaves such a point where the next question can use it.
"""

import asyncio
from contextlib import suppress
from dataclasses import dataclass
import json
import logging
from time import monotonic

from . import model_settings
from .llm import backends, completion_request, endpoint_slots, interactive_gate

logger = logging.getLogger(__name__)

# How often a shared part is read again, so other work does not push it out of the cache.
# Measured on 22 December 2026: untouched it lasted 80 s and was gone after 225 s. Reading it
# again while it is still cached takes about 0.35 s.
REFRESH_SECONDS = 45
# A shared part no question has used for this long is let go.
KEEP_SECONDS = 24 * 3600
# People and rooms differ in prompt and tools; this many variants are kept.
VARIANTS = 4
CHECK_SECONDS = 5
READ_SECONDS = 15
# A read this slow found nothing kept. Twice in a row means other work pushes the prompt out
# faster than it is refreshed: reading it again each time would only add to that load.
MISSED_SECONDS = 5
CROWDED_SECONDS = 600


@dataclass
class Shared:
    system: str
    tools: list[dict]
    used: float
    read: float = float("-inf")
    missed: int = 0

    def due(self, now: float) -> bool:
        return now - self.read >= (CROWDED_SECONDS if self.missed > 1 else REFRESH_SECONDS)


class Warmer:
    def __init__(self, variants: int = VARIANTS, read_seconds: float = READ_SECONDS,
                 backs_off: bool = False, local_only: bool = False) -> None:
        self.variants, self.read_seconds, self.backs_off = variants, read_seconds, backs_off
        # A prompt with personal details in it is only read ahead on a model at home.
        self.local_only = local_only
        self.shared: dict[str, Shared] = {}
        self.wake = asyncio.Event()

    def used(self, system: str, tools: list[dict]) -> None:
        """A question went out with this start."""
        key = json.dumps([system, tools], ensure_ascii=False)
        entry = self.shared.pop(key, None)
        if entry is None:
            entry = Shared(system, tools, 0)
            self.wake.set()
        entry.used, entry.missed = monotonic(), 0
        self.shared[key] = entry
        while len(self.shared) > self.variants:
            del self.shared[next(iter(self.shared))]

    async def read_due(self, state) -> int:
        """Read what is due, one at a time and only on a model nobody is waiting for."""
        done = 0
        for key, entry in list(self.shared.items()):
            now = monotonic()
            if now - entry.used > KEEP_SECONDS:
                self.shared.pop(key, None)
                continue
            if not entry.due(now):
                continue
            backend = backends(state.settings)[0][1]
            if self.local_only and not model_settings.is_local_endpoint(str(backend.url)):
                break
            slots = endpoint_slots(backend)
            if interactive_gate.busy() or not slots.free():
                break
            missed = entry.missed
            if self.backs_off:  # counted before it is known: a read that times out missed as well
                entry.missed, entry.read = missed + 1, now
            async with asyncio.timeout(self.read_seconds), slots:
                started = monotonic()
                response = await state.client.send(completion_request(
                    state.client, backend,
                    [{"role": "system", "content": entry.system}, {"role": "user", "content": "ok"}],
                    stream=False, tools=entry.tools, max_tokens=1, thinking_room=False,
                ))
                response.raise_for_status()
            entry.read = monotonic()
            entry.missed = missed + 1 if self.backs_off and entry.read - started > MISSED_SECONDS else 0
            done += 1
        return done

    async def run(self, state) -> None:
        while True:
            with suppress(TimeoutError):
                await asyncio.wait_for(self.wake.wait(), CHECK_SECONDS)
            self.wake.clear()
            try:
                await self.read_due(state)
            except Exception as error:  # noqa: BLE001 - a prompt not read ahead costs only time
                logger.info("The shared prompt could not be read ahead: %s", type(error).__name__)
