"""Every connection of the service comes from a pool: docs/platform.md, "Connections"."""

import ast
import asyncio
import os
from pathlib import Path

import psycopg
import pytest

from travelamulet_ai.daily_usage import DailyUsage
from travelamulet_ai.database import FACT_CONNECTIONS, facts_pool
from travelamulet_ai.tools.advisory import AdvisoryTool

SOURCE = Path(__file__).parents[1] / "src/travelamulet_ai"
OPENERS = {"connector", "AsyncConnectionPool", "ConnectionPool", "NullConnectionPool"}
# Programs of their own, with one or two connections each, and the helper that opens them. app.py
# calls the helper with an empty address, which only ever fails.
ALLOWED = {
    "daily_usage.py",
    "database.py",
    "embed.py",
    "llm/check.py",
    "load.py",
    "rescan.py",
    "tools/backfill.py",
    "updates/__main__.py",
    "updates/deliveries.py",
}


def openers_in(path: Path) -> list[str]:
    """What opens a connection or a pool. A plain `connect()` uses one that it was given."""
    found = []
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Call):
            attribute = getattr(node.func, "attr", None)
            name = attribute or getattr(node.func, "id", None)
            if name in OPENERS or attribute == "connect":
                found.append(ast.unparse(node))
        elif isinstance(node, ast.ImportFrom) and node.module == "psycopg":
            found += [f"import {name.name}" for name in node.names if name.name == "connect"]
    return found


def test_only_commands_open_connections_themselves() -> None:
    found = {}
    for path in SOURCE.rglob("*.py"):
        name = path.relative_to(SOURCE).as_posix()
        calls = openers_in(path)
        if calls and name not in ALLOWED:
            found[name] = calls
    assert found == {"app.py": ["connector('')"]}


@pytest.mark.anyio
async def test_many_lookups_share_the_pool_and_too_many_are_told_so(
    database: psycopg.Connection,
) -> None:
    schema = database.execute("SELECT current_schema()").fetchone()[0]
    dsn = os.environ["TRAVELAMULET_POSTGRES_TEST_DSN"]
    name = f"test-{schema[-8:]}"

    def open_now() -> int:
        return database.execute(
            "SELECT count(*) FROM pg_stat_activity WHERE application_name = %s", (f"{name}-facts",)
        ).fetchone()[0]

    async with facts_pool(dsn, name, options=f"-c search_path={schema},public") as pool:
        tool = AdvisoryTool(pool.connection, stale_hours=72)
        lookups = asyncio.gather(*(tool.get("wv-404") for _ in range(90)))
        most = 0
        while not lookups.done():
            most = max(most, open_now())
            await asyncio.sleep(0)
        # On a slow machine some wait too long. That is an answer too.
        reasons = {result.reason for result in await lookups}
        assert "unknown_place" in reasons <= {"unknown_place", "storage_unavailable"}
        assert 1 <= most <= FACT_CONNECTIONS

        # All are taken: an answer within the half second, and not a new connection.
        held = [pool.connection() for _ in range(FACT_CONNECTIONS)]
        for connection in held:
            await connection.__aenter__()
        started = asyncio.get_running_loop().time()
        assert (await tool.get("wv-404")).reason == "storage_unavailable"
        assert asyncio.get_running_loop().time() - started < 1
        assert open_now() == FACT_CONNECTIONS
        for connection in held:
            await connection.__aexit__(None, None, None)

        # The daily limits hold on these connections too, which commit on their own.
        usage = DailyUsage(pool.connection)
        day = database.execute("SELECT current_date").fetchone()[0]
        assert await usage.take(day, {"a": (1, 5), "b": (6, 5)}) == "b"
        assert await usage.used(day) == {}
        assert await usage.take(day, {"a": (1, 5)}) is None
        assert await usage.used(day) == {"a": 1}
