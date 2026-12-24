"""The service's connections to PostgreSQL. All of them come from the two pools here.

PostgreSQL allows 50 connections for everything, and docs/platform.md, "Connections", says who gets
how many. A pool makes the others wait a moment; a connection opened beside it takes one from
somebody else. tests/test_database.py keeps it that way.

Two pools and not one, so that many page views cannot keep a search waiting.
"""

import psycopg
from psycopg_pool import AsyncConnectionPool

SEARCH_CONNECTIONS = 6
FACT_CONNECTIONS = 2


def search_pool(database_url: str, name: str, timeout_seconds: float) -> AsyncConnectionPool:
    """For search, the names of the places, and readiness."""

    async def prepare_connection(connection: psycopg.AsyncConnection) -> None:
        # Search never writes, and gives up when nobody waits for the answer any more.
        timeout = round(timeout_seconds * 1000)
        await connection.execute("SET default_transaction_read_only = on")
        await connection.execute(
            "SELECT set_config('statement_timeout', %s, false)", (str(timeout),)
        )

    # A word search and a vector search run at once, so a search uses two connections.
    return AsyncConnectionPool(
        database_url,
        min_size=2,
        max_size=SEARCH_CONNECTIONS,
        timeout=2,
        max_waiting=40,
        open=False,
        check=AsyncConnectionPool.check_connection,
        configure=prepare_connection,
        kwargs={
            "autocommit": True,
            # A plan for "any region" would be wrong for one region, so plan every time.
            "prepare_threshold": None,
            "application_name": name,
            "connect_timeout": 3,
        },
    )


def facts_pool(database_url: str, name: str, *, options: str = "") -> AsyncConnectionPool:
    """For climates, advisories, and the daily limits: reads and writes of a few rows."""
    return AsyncConnectionPool(
        database_url,
        min_size=1,
        max_size=FACT_CONNECTIONS,
        # The API waits one second. Whoever cannot be served in half of it hears so.
        timeout=0.5,
        max_waiting=100,
        open=False,
        check=AsyncConnectionPool.check_connection,
        kwargs={
            "autocommit": True,
            "application_name": f"{name}-facts",
            "connect_timeout": 3,
            "options": f"-c statement_timeout=5000 {options}",
        },
    )
