"""Staff pools whose capacity follows shift rosters and absences."""

from collections.abc import Iterator
from dataclasses import dataclass, field

import simpy

BLOCKER_PRIORITY = -1_000_000


class ShiftedPool:
    """A priority resource whose effective capacity can change over time.

    SimPy resources have fixed capacity, so the pool is created at its maximum
    size and unstaffed slots are held by high-priority "blocker" requests.
    Lowering capacity never interrupts work in progress: blockers simply take
    the next slots that free up, like a staff member finishing their patient
    before going off shift.
    """

    def __init__(self, env: simpy.Environment, name: str, max_capacity: int) -> None:
        self.env = env
        self.name = name
        self.max_capacity = max(1, max_capacity)
        self.resource = simpy.PriorityResource(env, capacity=self.max_capacity)
        self._blockers: list[simpy.resources.resource.PriorityRequest] = []
        self.capacity = 0
        self.set_capacity(0)

    def set_capacity(self, n: int) -> None:
        n = max(0, min(self.max_capacity, n))
        self.capacity = n
        want_blocked = self.max_capacity - n
        while len(self._blockers) < want_blocked:
            self._blockers.append(self.resource.request(priority=BLOCKER_PRIORITY))
        while len(self._blockers) > want_blocked:
            # Prefer withdrawing blockers that are still waiting for a slot.
            pending = [b for b in self._blockers if not b.triggered]
            blocker = pending[-1] if pending else self._blockers[-1]
            self._blockers.remove(blocker)
            if blocker.triggered:
                self.resource.release(blocker)
            else:
                blocker.cancel()

    def request(self, priority: float = 0.0):
        return self.resource.request(priority=priority)

    @property
    def busy(self) -> int:
        held = sum(1 for b in self._blockers if b.triggered)
        return self.resource.count - held

    @property
    def queue_length(self) -> int:
        pending = sum(1 for b in self._blockers if not b.triggered)
        return len(self.resource.queue) - pending


@dataclass
class RosterEntry:
    """One rostered staff member (backed by a ``Staff`` row)."""

    staff_id: int
    pool: str
    shift: str
    department: str | None


@dataclass
class Roster:
    entries: list[RosterEntry] = field(default_factory=list)

    def for_shift(self, pool: str, shift: str) -> Iterator[RosterEntry]:
        return (e for e in self.entries if e.pool == pool and e.shift == shift)
