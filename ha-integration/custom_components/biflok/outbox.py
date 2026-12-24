"""What is waiting to be sent to Biflok. Nothing here needs Home Assistant, so it tests alone."""

from collections import OrderedDict, deque
from collections.abc import Callable
from uuid import uuid4

MAX_WAITING = 500
MAX_BATCH = 100
MAX_CONTEXTS = 1000


class Causes:
    """Remember which contexts belong to automations and scripts, to tell them from people."""

    def __init__(self) -> None:
        self._automated: OrderedDict[str, None] = OrderedDict()

    def automated(self, context_id: str) -> None:
        self._automated[context_id] = None
        self._automated.move_to_end(context_id)
        while len(self._automated) > MAX_CONTEXTS:
            self._automated.popitem(last=False)

    def of(self, context) -> str:
        # A context with a parent was made by an automation or script that something else started.
        if context.id in self._automated or context.parent_id is not None:
            return "automation"
        return "user" if context.user_id is not None else "device"


class Outbox:
    """A bounded queue of events, and the one batch that is on its way.

    A batch keeps its number until it is acknowledged, so sending it again after a lost
    connection stores it once. When the queue is full the oldest event is dropped and counted.
    """

    def __init__(self, bridge_id: str) -> None:
        self.bridge_id = bridge_id
        self.session = uuid4().hex
        self._seq = 0
        self._waiting: deque[dict] = deque()
        self._dropped = 0
        self._sending: dict | None = None

    def add(self, event: dict) -> None:
        if len(self._waiting) >= MAX_WAITING:
            self._waiting.popleft()
            self._dropped += 1
        self._waiting.append(event)

    def __bool__(self) -> bool:
        return bool(self._waiting) or self._sending is not None

    def clear(self) -> None:
        """Forget everything: Biflok does not want events now."""
        self._waiting.clear()
        self._dropped = 0
        self._sending = None

    def batch(self, states: Callable[[], dict] | None = None) -> dict:
        """The unacknowledged batch again, or the next one.

        ``states`` is read only when this batch empties the queue: a current state sent ahead of
        older events would be overwritten by them.
        """
        if self._sending is None:
            events = [self._waiting.popleft() for _ in range(min(MAX_BATCH, len(self._waiting)))]
            self._seq += 1
            self._sending = {
                "type": "events", "bridge_id": self.bridge_id, "session": self.session, "seq": self._seq,
                "dropped": self._dropped, "events": events,
                "states": states() if states is not None and not self._waiting else {},
            }
            self._dropped = 0
        return self._sending

    def acknowledge(self, seq: int) -> None:
        if self._sending is None or self._sending["seq"] != seq:
            raise ValueError("Biflok acknowledged another batch")
        self._sending = None

    def refuse(self) -> None:
        """Give up on a batch Biflok will not take, so it cannot hold back the rest for ever."""
        if self._sending is not None:
            self._dropped += len(self._sending["events"]) + self._sending["dropped"]
            self._sending = None
