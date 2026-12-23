import os
import socket
import uuid
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest

from travelamulet_ai.wikivoyage.dump import Page, read_pages

OUTSIDE_SETTINGS = (
    "HOST",
    "PORT",
    "APP_ENV",
    "APP_VERSION",
    "LOG_LEVEL",
    "OTEL_SERVICE_NAME",
    "OTEL_EXPORTER_OTLP_ENDPOINT",
)


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ignore the machine's own settings and refuse every network connection."""
    for name in OUTSIDE_SETTINGS:
        monkeypatch.delenv(name, raising=False)

    def refuse(*_: object) -> None:
        raise AssertionError("a test tried to use the network")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)


FIXTURES = Path(__file__).parent / "fixtures"
MIGRATION = Path(__file__).parents[2] / "internal/db/migrations/postgres/009_search_data.sql"


@pytest.fixture(scope="session")
def dump() -> Path:
    return FIXTURES / "pages.xml"


@pytest.fixture(scope="session")
def pages(dump: Path) -> dict[str, Page]:
    return {page.title: page for page in read_pages(dump)}


def count_tokens(texts: list[str]) -> list[int]:
    """Stand in for the real vocabulary, which is a download."""
    return [len(text) // 4 + 1 for text in texts]


@pytest.fixture
def database() -> Iterator[psycopg.Connection]:
    """A new schema with the search tables, in the PostgreSQL the Go tests use too."""
    dsn = os.environ.get("TRAVELAMULET_POSTGRES_TEST_DSN")
    if not dsn:
        pytest.skip("TRAVELAMULET_POSTGRES_TEST_DSN is not set")
    schema = f"ai_test_{uuid.uuid4().hex}"
    with psycopg.connect(
        dsn, autocommit=True, options=f"-c search_path={schema},public"
    ) as connection:
        connection.execute(f'CREATE SCHEMA "{schema}"')
        try:
            with connection.transaction():
                connection.execute(MIGRATION.read_text().split("-- +goose Down")[0])
            yield connection
        finally:
            connection.execute(f'DROP SCHEMA "{schema}" CASCADE')
