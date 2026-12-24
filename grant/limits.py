"""How many calls one caller may make, and how many requests are at work at once."""

import threading
import time
from collections import Counter, deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from anyio import Event, fail_after

from .errors import GrantError

CALLER_REQUESTS_PER_MINUTE = 600
# Python runs one thread at a time. With forty requests at work, the usual number, each
# one that asked the database had to wait for all others to get the processor back, even
# while it held the write lock. The rest now wait before they start, in order of arrival.
#
# Reading and writing share these places on purpose: readers with places of their own took
# the processor from whoever held the write lock. One place is left to readers, because all
# others can be waiting for that lock.
AT_WORK = 8
SIGNING_IN = 4
# These wait for something else and have places of their own: a test mail for another server,
# a search or export of the audit log for the whole log to be read.
APART = {"test mail": 2, "audit log": 1}
WAIT_SECONDS = 10


class Places:
    """Used by the event loop alone, so it needs no lock."""

    def __init__(self) -> None:
        self.at_work: Counter[str] = Counter()
        self.waiting: deque[tuple[str, Event]] = deque()

    @staticmethod
    def kind(method: str, path: str) -> str:
        if path.startswith("/api/v1/admin/audit/"):
            return "audit log"
        if method in ("GET", "HEAD"):
            return "read"
        if path == "/api/v1/auth/login":
            return "sign in"
        if path == "/api/v1/admin/mail-test" or path.endswith("/test-send"):
            return "test mail"
        return "write"

    def _start(self, kind: str) -> bool:
        busy = self.at_work
        if kind in APART:
            free = busy[kind] < APART[kind]
        else:
            others = busy["write"] + busy["sign in"]
            free = busy["read"] + others < AT_WORK and (
                kind == "read" or others < AT_WORK - 1
            ) and (kind != "sign in" or busy[kind] < SIGNING_IN)
        busy[kind] += free
        return free

    def _finish(self, kind: str) -> None:
        self.at_work[kind] -= 1
        for entry in list(self.waiting):
            if self._start(entry[0]):
                self.waiting.remove(entry)
                entry[1].set()

    @asynccontextmanager
    async def taken(self, method: str, path: str) -> AsyncIterator[None]:
        kind = self.kind(method, path)
        if not self._start(kind):
            entry = (kind, Event())
            self.waiting.append(entry)
            try:
                with fail_after(WAIT_SECONDS):
                    await entry[1].wait()
            except BaseException as exc:
                if entry[1].is_set():
                    self._finish(kind)
                else:
                    self.waiting.remove(entry)
                if isinstance(exc, TimeoutError):
                    # Nothing has started, so the caller may safely repeat the request.
                    raise GrantError("DATABASE_BUSY", 503) from None
                raise
        try:
            yield
        finally:
            self._finish(kind)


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
