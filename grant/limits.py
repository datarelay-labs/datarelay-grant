"""How many calls one caller may make, counted without touching the database."""

import threading
import time

from anyio import CapacityLimiter

from .errors import GrantError

CALLER_REQUESTS_PER_MINUTE = 600
# Python runs one thread at a time. With forty requests at work, the usual number, each
# one that asked the database had to wait for all others to get the processor back, even
# while it held the write lock. The rest now wait before they start.
REQUESTS_AT_WORK = 8
# A test mail waits for another server; it must not take a place from other requests.
TEST_MAILS = CapacityLimiter(2)


class RequestCounter:
    """Count requests in memory: a database write per request, even for reading,
    made every page wait for the disk. One process serves an installation, and
    losing a one-minute count at a restart is harmless. Sign-in and PIN attempts
    stay in the database.
    """

    def __init__(self) -> None:
        self.windows: dict[str, tuple[int, float]] = {}
        self.guard = threading.Lock()

    def check(self, limits: list[tuple[str, int, int]]) -> None:
        now, exceeded = time.monotonic(), False
        with self.guard:
            if len(self.windows) > 10_000:
                self.windows = {k: v for k, v in self.windows.items() if v[1] > now}
            for key, limit, seconds in limits:
                hits, until = self.windows.get(key, (0, 0.0))
                hits, until = (hits + 1, until) if until > now else (1, now + seconds)
                self.windows[key] = hits, until
                exceeded = exceeded or hits > limit
        if exceeded:
            raise GrantError("RATE_LIMITED", 429)
