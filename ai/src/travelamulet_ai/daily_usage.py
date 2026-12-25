"""Daily allowances, counted in PostgreSQL so that every copy of the service shares them."""

from collections.abc import Callable, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import UTC, date, datetime, time, timedelta

import psycopg

# Opens a connection for one unit of work. A pool's `connection` method fits too.
Connect = Callable[[], AbstractAsyncContextManager[psycopg.AsyncConnection]]


def connector(database_url: str, *, options: str = "") -> Connect:
    """Open a new connection each time. For commands only: the service uses the pools of
    `travelamulet_ai.database`."""

    @asynccontextmanager
    async def connect():
        if not database_url:
            raise psycopg.OperationalError("DATABASE_URL is not set")
        # Waiting on a broken database would hold up a visitor for nothing.
        async with await psycopg.AsyncConnection.connect(
            database_url, connect_timeout=3, options=f"-c statement_timeout=5000 {options}"
        ) as connection:
            yield connection

    return connect


def next_reset(now: datetime) -> datetime:
    """Allowances start again at midnight UTC."""
    return datetime.combine(now.astimezone(UTC).date() + timedelta(days=1), time(), UTC)


class DailyUsage:
    def __init__(self, connect: Connect) -> None:
        self._connect = connect

    async def take(self, day: date, meters: Mapping[str, tuple[int, int]]) -> str | None:
        """Add an amount to each meter, or to none of them.

        `meters` maps a name to (amount, limit). Returns the meter that would have passed its
        limit, or None when all of them were taken. The row lock of the upsert makes two copies of
        the service wait for each other, and the second one compares against the first one's total.
        """
        exhausted = None
        async with self._connect() as connection, connection.transaction() as transaction:
            # In one order everywhere, so two takers cannot each hold what the other needs.
            for meter, (amount, limit) in sorted(meters.items()):
                taken = (
                    amount <= limit
                    and await (
                        await connection.execute(
                            """INSERT INTO daily_usage AS u (day, meter, amount) VALUES (%s, %s, %s)
                           ON CONFLICT (day, meter) DO UPDATE
                           SET amount = u.amount + excluded.amount
                           WHERE u.amount + excluded.amount <= %s
                           RETURNING amount""",
                            (day, meter, amount, limit),
                        )
                    ).fetchone()
                )
                if not taken:
                    exhausted = meter
                    raise psycopg.Rollback(transaction)
        return exhausted

    async def exhaust(self, day: date, meter: str, limit: int) -> None:
        """Count a meter as used up, because the other side says so. It never goes down."""
        async with self._connect() as connection:
            await connection.execute(
                """INSERT INTO daily_usage AS u (day, meter, amount) VALUES (%s, %s, %s)
                   ON CONFLICT (day, meter) DO UPDATE
                   SET amount = greatest(u.amount, excluded.amount)""",
                (day, meter, limit),
            )

    async def adjust(self, day: date, changes: Mapping[str, int]) -> None:
        """Correct amounts taken earlier, up or down, without looking at a limit."""
        async with self._connect() as connection, connection.transaction():
            for meter, change in sorted(changes.items()):
                await connection.execute(
                    """UPDATE daily_usage SET amount = greatest(amount + %s, 0)
                       WHERE day = %s AND meter = %s""",
                    (change, day, meter),
                )

    async def used(self, day: date) -> dict[str, int]:
        async with self._connect() as connection:
            rows = await connection.execute(
                "SELECT meter, amount FROM daily_usage WHERE day = %s", (day,)
            )
            return dict(await rows.fetchall())
