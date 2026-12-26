"""Short-lived, process-local conversational focus. Never store transcripts on disk."""

from dataclasses import dataclass, field
from time import monotonic


@dataclass
class Proposal:
    args: dict
    targets: dict
    expires: float
    before: list


@dataclass(frozen=True)
class Forecast:
    city: str
    day: str
    metric: str
    country: str = ""


@dataclass
class Session:
    expires: float = 0
    busy: bool = False
    checked: tuple = ()
    focus: tuple = ()
    identities: dict = field(default_factory=dict)
    facet: str = "stan"
    active_only: bool = False
    compare: bool = False
    public: str = ""
    research: tuple = ()
    weather: Forecast | None = None
    history: tuple = ()
    clarification: tuple = ()
    pending: Proposal | None = None

    def remember(self, text: str, reply: str):
        """Keep eight exchanges in RAM, outside the short-lived action state."""
        self.history = (*self.history[-7:], (text[:800], reply[:650]))

    def reset(self):
        self.checked = self.focus = self.clarification = ()
        self.identities = {}
        self.facet = "stan"
        self.active_only = False
        self.compare = False
        self.public = ""
        self.research = ()
        self.weather = None
        self.pending = None


class Sessions:
    """Reject simultaneous turns on one source and never copy context across users."""

    def __init__(self):
        self._store = {}

    def acquire(self, key) -> Session | None:
        now = monotonic()
        for k, s in list(self._store.items()):
            if not s.busy and s.expires <= now:
                del self._store[k]
        if key in self._store and self._store[key].busy:
            return None
        if key not in self._store and len(self._store) >= 64:
            return None
        session = self._store.setdefault(key, Session())
        session.busy = True
        return session

    def release(self, session):
        session.busy = False
        session.expires = monotonic() + 300

    def clear(self):
        self._store.clear()
