"""How many calls one caller may make, counted without touching the database."""

import threading
import time

from .errors import GrantError

CALLER_REQUESTS_PER_MINUTE = 600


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
