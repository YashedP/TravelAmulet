"""Counts how often a message was handed to a worker, in the database.

A page that kills the worker's process takes every count in its memory along, and Kafka hands the
message to the next worker without saying that it did so before.
"""

from typing import Protocol

import psycopg


class Message(Protocol):
    def topic(self) -> str: ...
    def partition(self) -> int: ...
    def offset(self) -> int: ...


class Deliveries:
    """One row for each message that is being worked on, or that a worker died with."""

    def __init__(self, database_url: str) -> None:
        self._database_url = database_url
        self._connection: psycopg.Connection | None = None

    def begin(self, message: Message) -> int:
        """Count this delivery, and return how many there were."""
        # Kafka counts from zero again when its disk was lost, so an old row means nothing.
        row = self._execute(
            """INSERT INTO message_deliveries AS d
                   (topic, partition_id, message_offset, deliveries, delivered_at)
               VALUES (%s, %s, %s, 1, clock_timestamp())
               ON CONFLICT (topic, partition_id, message_offset) DO UPDATE SET
                   deliveries = CASE WHEN d.delivered_at < clock_timestamp() - interval '1 day'
                                     THEN 1 ELSE d.deliveries + 1 END,
                   delivered_at = excluded.delivered_at
               RETURNING deliveries""",
            message,
        ).fetchone()
        assert row is not None  # noqa: S101 - RETURNING of an upsert always gives a row.
        return row[0]

    def end(self, message: Message) -> None:
        """The message was handled or set aside."""
        self._execute(
            """DELETE FROM message_deliveries
               WHERE (topic, partition_id, message_offset) = (%s, %s, %s)""",
            message,
        )

    def give_back(self, message: Message) -> None:
        """The worker was told to stop, so this delivery was not the message's fault."""
        self._execute(
            """UPDATE message_deliveries SET deliveries = deliveries - 1
               WHERE (topic, partition_id, message_offset) = (%s, %s, %s)""",
            message,
        )

    def close(self) -> None:
        if self._connection is not None:
            self._connection.close()

    def _execute(self, query: str, message: Message) -> psycopg.Cursor:
        if self._connection is None or self._connection.closed:
            self._connection = psycopg.connect(
                self._database_url, autocommit=True, connect_timeout=5
            )
        try:
            return self._connection.execute(
                query, (message.topic(), message.partition(), message.offset())
            )
        except psycopg.Error:
            self._connection.close()
            raise
