"""A circuit breaker: after repeated failures, stop asking for a while."""

import time
from collections.abc import Callable
from enum import IntEnum


class BreakerState(IntEnum):
    """The numbers are what the metric reports."""

    CLOSED = 0
    HALF_OPEN = 1
    OPEN = 2


class Attempt:
    """Permission to try once. Exactly one of its methods counts; later ones do nothing."""

    def __init__(self, breaker: "Breaker", *, probe: bool) -> None:
        self._breaker = breaker
        self._probe = probe
        self._done = False

    def succeeded(self) -> None:
        self._finish(failed=False)

    def failed(self) -> None:
        self._finish(failed=True)

    def abandoned(self) -> None:
        """The attempt ended without saying anything about the provider."""
        self._finish(failed=None)

    def _finish(self, *, failed: bool | None) -> None:
        if not self._done:
            self._done = True
            self._breaker._record(failed=failed, probe=self._probe)


class Breaker:
    """Each copy of the service has its own, in memory: a copy with a broken network should not
    stop the other one, and a new copy finds out by itself within a few calls."""

    def __init__(
        self, failures: int, open_seconds: float, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._limit = failures
        self._open_seconds = open_seconds
        self._clock = clock
        self._failures = 0
        self._opened_at: float | None = None
        self._probing = False

    @property
    def state(self) -> BreakerState:
        if self._opened_at is None:
            return BreakerState.CLOSED
        if self._probing or self._clock() - self._opened_at >= self._open_seconds:
            return BreakerState.HALF_OPEN
        return BreakerState.OPEN

    def try_acquire(self) -> Attempt | None:
        """Allow every attempt while closed, none while open, and one at a time in between."""
        state = self.state
        if state is BreakerState.OPEN or self._probing:
            return None
        self._probing = state is BreakerState.HALF_OPEN
        return Attempt(self, probe=self._probing)

    def _record(self, *, failed: bool | None, probe: bool) -> None:
        if probe:
            self._probing = False
        elif self._opened_at is not None:
            return  # It started before the breaker opened, so it is old news.
        if failed is None:
            return
        if not failed:
            self._failures = 0
            self._opened_at = None
            return
        self._failures += 1
        if probe or self._failures >= self._limit:
            self._opened_at = self._clock()
