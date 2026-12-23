"""The daily limit on answers and money."""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime

import psycopg

from travelamulet_ai.daily_usage import DailyUsage, next_reset
from travelamulet_ai.llm.settings import ModelSettings
from travelamulet_ai.llm.types import Unavailable, Usage

logger = logging.getLogger(__name__)

ANSWERS = "model_answers"
COST = "model_cost_nano_usd"
NANO = 1_000_000_000


@dataclass(frozen=True, slots=True)
class Prices:
    """US dollars per million tokens."""

    input: float = 0
    cached_input: float = 0
    cache_write: float = 0
    output: float = 0

    @classmethod
    def of(cls, settings: ModelSettings) -> "Prices":
        if settings.provider != "openai":
            return cls()
        full = settings.price_input
        cached, write = settings.price_cached_input, settings.price_cache_write
        # Unknown discounts count as none, and an unknown surcharge as OpenAI's 25%.
        return cls(
            input=full,
            cached_input=full if cached is None else cached,
            cache_write=full * 1.25 if write is None else write,
            output=settings.price_output,
        )

    def cost_nano_usd(self, usage: Usage) -> int:
        plain = max(usage.input_tokens - usage.cached_input_tokens - usage.cache_write_tokens, 0)
        # Dollars per million tokens are thousands of nano-dollars per token.
        return round(
            1000
            * (
                plain * self.input
                + usage.cached_input_tokens * self.cached_input
                + usage.cache_write_tokens * self.cache_write
                + usage.output_tokens * self.output
            )
        )

    def worst_case_nano_usd(self, input_bytes: int, max_output_tokens: int) -> int:
        """A token is at least one byte, so the text's size bounds its tokens."""
        return round(
            1000
            * (
                input_bytes * max(self.input, self.cache_write, self.cached_input)
                + max_output_tokens * self.output
            )
        )


@dataclass(frozen=True, slots=True)
class Reservation:
    day: date
    cost: int
    answers: int


class Budget:
    """Takes the worst case before a call and gives back the difference afterwards. If the process
    dies in between, the money stays counted: the limit errs on the safe side."""

    def __init__(
        self,
        usage: DailyUsage | None,
        daily_answers: int,
        daily_cost_usd: float,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._usage = usage
        self._answers = daily_answers
        self._cost = round(daily_cost_usd * NANO)
        self._now = now

    async def reserve(self, cost: int, *, starts_answer: bool) -> Reservation | Unavailable:
        now = self._now()
        reservation = Reservation(now.astimezone(UTC).date(), cost, int(starts_answer))
        if self._usage is None:
            return reservation
        meters = {COST: (cost, self._cost)}
        if starts_answer:
            meters[ANSWERS] = (1, self._answers)
        try:
            exhausted = await self._usage.take(reservation.day, meters)
        except psycopg.Error as error:
            # Not knowing what was spent is a reason not to spend more.
            logger.warning("model budget is unknown", extra={"error_type": type(error).__name__})
            return Unavailable("budget_unknown")
        if exhausted:
            return Unavailable("budget_exhausted", resets_at=next_reset(now))
        return reservation

    async def settle(self, reservation: Reservation, cost: int | None, *, answered: bool) -> None:
        """Replace the reserved cost with the real one. None means the provider may have charged
        for a reply we never got, so the worst case stays."""
        changes = {}
        if cost is not None and cost != reservation.cost:
            changes[COST] = cost - reservation.cost
        if reservation.answers and not answered:
            changes[ANSWERS] = -reservation.answers
        if self._usage is None or not changes:
            return
        try:
            await self._usage.adjust(reservation.day, changes)
        except psycopg.Error as error:
            logger.warning(
                "model budget was not settled", extra={"error_type": type(error).__name__}
            )
