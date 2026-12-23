"""Messages that leave with a transaction. The Go relay sends what is in the table `outbox`."""

import json
from collections.abc import Iterable

import psycopg
from google.protobuf.message import Message
from opentelemetry import propagate

from travelamulet_ai.generated.travelamulet.events.v1.events_pb2 import PageChange

PAGE_CHANGES = "wikivoyage.page-changes"
EMBEDDING_REQUESTS = "wikivoyage.embedding-requests"
DEAD_LETTERS = "wikivoyage.dead-letters"
WORKER_GROUP = "embedding-worker"


def headers(message: Message) -> dict[str, str]:
    """What travels beside a message: its type and the current trace, as in internal/events."""
    carrier = {"schema": message.DESCRIPTOR.full_name}
    propagate.inject(carrier)
    return carrier


def request_refresh(connection: psycopg.Connection, pages: Iterable[tuple[int, str]]) -> None:
    """Have pages fetched and embedded again, given their ids and titles."""
    rows = []
    for page_id, title in pages:
        change = PageChange(kind=PageChange.KIND_REFRESH, page_id=page_id, title=title)
        rows.append((PAGE_CHANGES, title, change.SerializeToString(), json.dumps(headers(change))))
    with connection.cursor() as cursor:
        cursor.executemany(
            """INSERT INTO outbox (topic, key, payload, headers, created_at)
               VALUES (%s, %s, %s, %s::jsonb, clock_timestamp())""",
            rows,
        )
