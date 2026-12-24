"""Serve the active routing revision and recent-turn context to live conversation routing."""

import asyncio
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
import logging
from time import monotonic
from typing import cast

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from .. import conversation_settings
from .catalog import RoutingConfig
from .engine import Classifier, RouteLimits, Router, RouteResult, SemanticIndex

logger = logging.getLogger("biflok.routing")


class LiveRouting:
    """Build the live router from the newest saved routing revision.

    The active revision is checked at most every ``ttl`` seconds, and a saved
    revision invalidates the cache immediately. Revision 0 means no revision has
    been saved, so the seed catalog applies.
    """

    def __init__(self, engine: AsyncEngine, base: Router,
                 make_classifier: Callable[[RoutingConfig], Classifier | None], ttl: float = 5.0) -> None:
        self.engine = engine
        self.base = base
        self.make_classifier = make_classifier
        self.ttl = ttl
        self.revision = 0
        self.current = Router(base.catalog, base.semantic, make_classifier(base.catalog.config),
                              limits=base.limits)
        self.checked = float("-inf")
        self.lock = asyncio.Lock()

    def invalidate(self) -> None:
        self.checked = float("-inf")

    async def router(self) -> tuple[int, Router]:
        if monotonic() - self.checked < self.ttl:
            return self.revision, self.current
        async with self.lock:
            if monotonic() - self.checked < self.ttl:
                return self.revision, self.current
            try:
                await self.refresh()
            except Exception:
                logger.exception("Could not load the active routing revision. Keeping revision %s.", self.revision)
            self.checked = monotonic()
        return self.revision, self.current

    async def read_limits(self) -> None:
        """Take the household's saved voice thresholds, so a tuned gate needs no restart."""
        try:
            settings, _ = await conversation_settings.get(self.engine)
        except Exception:  # noqa: BLE001 - a lost setting falls back to the last good ones
            logger.warning("The saved voice thresholds could not be read.", exc_info=True)
            return
        self.current.limits = RouteLimits.from_settings(settings)

    async def refresh(self) -> None:
        await self.read_limits()
        async with self.engine.connect() as connection:
            active = await connection.scalar(text("SELECT COALESCE(max(id), 0) FROM routing_revisions"))
            if active == self.revision:
                return
            definition = await connection.scalar(
                text("SELECT definition FROM routing_revisions WHERE id = :id"), {"id": active},
            ) if active else None
        config = RoutingConfig.model_validate(definition) if definition is not None else self.base.catalog.config
        semantic = (cast(SemanticIndex, self.base.semantic).for_config(config)
                    if self.base.semantic is not None else None)
        self.current = Router(self.base.catalog.with_config(config), semantic, self.make_classifier(config))
        self.revision = active
        logger.info("Live routing uses revision %s.", active)


class StaticRouting:
    """A fixed router, for tests and callers without a database."""

    def __init__(self, router: Router, revision: int = 0) -> None:
        self.current = router
        self.revision = revision

    def invalidate(self) -> None:
        pass

    async def router(self) -> tuple[int, Router]:
        return self.revision, self.current


@dataclass(frozen=True)
class RecentRoute:
    at: float
    expert: str | None
    capabilities: tuple[str, ...]
    reply: str | None


class RecentTurns:
    """Remember the last route per conversation for follow-up windows.

    The longest follow-up window is five minutes, so this short-lived in-memory
    record is enough. It is lost on restart, which only makes a follow-up look new.
    """

    def __init__(self, limit: int = 2048, max_age: float = 900) -> None:
        self.limit = limit
        self.max_age = max_age
        self.items: OrderedDict[str, RecentRoute] = OrderedDict()
        # The last words at each satellite, silent turns included: a person who says the
        # same thing twice has been ignored, and that is worth knowing whatever we decided.
        self.words: OrderedDict[str, tuple[float, str]] = OrderedDict()

    def forget_person(self, person: str) -> None:
        for key in list(self.items):
            # Person-aware keys use assistant:person:trust:shared:session.
            pieces = key.split(":", 4)
            if len(pieces) == 5 and pieces[1] == person and pieces[2] in {"verified", "recognized", "probable"}:
                self.items.pop(key)

    def get(self, key: str | None) -> RecentRoute | None:
        if key is None or (item := self.items.get(key)) is None:
            return None
        if monotonic() - item.at > self.max_age:
            self.items.pop(key, None)
            return None
        return item

    def remember(self, key: str | None, result: RouteResult) -> None:
        if key is None or result.lane == "silent":
            return
        previous = self.items.pop(key, None)
        self.items[key] = RecentRoute(monotonic(), result.expert, tuple(result.capabilities),
                                      previous.reply if previous else None)
        while len(self.items) > self.limit:
            self.items.popitem(last=False)

    def heard(self, key: str | None, text: str) -> None:
        if key is None or not text:
            return
        self.words.pop(key, None)
        self.words[key] = (monotonic(), " ".join(text.casefold().split()))
        while len(self.words) > self.limit:
            self.words.popitem(last=False)

    def last_words(self, key: str | None) -> tuple[float, str] | None:
        if key is None or (entry := self.words.get(key)) is None:
            return None
        if monotonic() - entry[0] > self.max_age:
            self.words.pop(key, None)
            return None
        return entry

    def reply(self, key: str | None, reply: str) -> None:
        """Keep what was said, also when no route led to it: a fast answer ("It's four twenty in the
        afternoon.") opens the conversation as much as a model's does (turn 2432)."""
        if key is None or not reply:
            return
        item = self.items.pop(key, None)
        self.items[key] = RecentRoute(monotonic(), item.expert if item else None,
                                      item.capabilities if item else (), reply[-2048:])
        while len(self.items) > self.limit:
            self.items.popitem(last=False)
