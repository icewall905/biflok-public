"""Short-lived, person-scoped conversation history."""

from collections import OrderedDict, deque
from time import monotonic


class Continuity:
    def __init__(self) -> None:
        self.entries = OrderedDict()

    @staticmethod
    def key(turn):
        principal = turn._principal
        if (principal and principal.person_key and principal.trust in {"recognized", "verified"}
                and principal.source not in {"console_lab", "agent"} and principal.allows("memory")):
            return principal.person_key, turn.assistant_id
        return None

    def history(self, turn, limit: int) -> list[dict[str, str]]:
        key = self.key(turn)
        if key is None or limit <= 0:
            return []
        cutoff = monotonic() - 600
        entries = self.entries.get(key, ())
        return [
            {"role": role, "content": content}
            for timestamp, question, reply in entries if timestamp >= cutoff
            for role, content in (("user", question), ("assistant", reply))
        ][-limit:]

    def remember(self, turn, reply: str) -> None:
        key = self.key(turn)
        if key is None or not reply:
            return
        history = self.entries.setdefault(key, deque(maxlen=20))
        history.append((monotonic(), turn.text[:2048], reply[:2048]))
        self.entries.move_to_end(key)
        while len(self.entries) > 256:
            self.entries.popitem(last=False)

    def forget(self, person: str) -> None:
        for key in list(self.entries):
            if key[0] == person:
                del self.entries[key]
