"""One page at a time: what an edit, a move, and a deletion change, and what they leave alone."""

import os
import signal
import subprocess
import sys
import uuid
from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import psycopg
import pytest
from confluent_kafka import Consumer, KafkaError, Producer
from confluent_kafka.admin import AdminClient, NewTopic
from conftest import count_tokens
from opentelemetry.metrics import NoOpMeter
from opentelemetry.trace import NoOpTracer
from test_index_versions import LARGE, SMALL, FakeEmbedder, build

from travelamulet_ai import index_versions as iv
from travelamulet_ai.generated.travelamulet.events.v1.events_pb2 import (
    DeadLetter,
    EmbeddingRequest,
    PageChange,
)
from travelamulet_ai.load import load
from travelamulet_ai.updates import apply as updates
from travelamulet_ai.updates.apply import Applied, ModelMissingError, apply_page
from travelamulet_ai.updates.deliveries import Deliveries
from travelamulet_ai.updates.outbox import EMBEDDING_REQUESTS
from travelamulet_ai.updates.worker import Worker

PAGE = 900_001
TEXT = """'''Testville''' is a small port.
{{geo|11.5|43.1}}

==See==
* {{see|name=Old Museum|content=Ships and maps.}}

==Eat==
Fish by the harbour.

{{IsPartOf|Djibouti}}
{{usablecity}}
"""


class Desk:
    """A corpus with an active index, and the models for it."""

    def __init__(self, connection: psycopg.Connection) -> None:
        self.connection = connection
        self.embedders = {model.name: FakeEmbedder(model) for model in (SMALL, LARGE)}
        self.active = build(connection, SMALL)
        iv.activate(connection, self.active.id)

    def edit(
        self, text: str = TEXT, revision: int = 100, title: str = "Testville", **changes: object
    ) -> None:
        """Do what the Go pipeline does when a page changed."""
        row = {
            "page": PAGE, "title": title, "namespace": 0, "revision": revision, "text": text,
            "deleted": False, "now": datetime.now(UTC),
        } | changes  # fmt: skip
        self.connection.execute(
            """INSERT INTO article_sources
               VALUES (%(page)s, %(title)s, %(namespace)s, 'wikitext', %(revision)s, %(now)s,
                       %(text)s, %(deleted)s, %(now)s)
               ON CONFLICT (page_id) DO UPDATE SET title = excluded.title,
                   namespace = excluded.namespace, revision_id = excluded.revision_id,
                   wikitext = excluded.wikitext, deleted = excluded.deleted,
                   fetched_at = excluded.fetched_at""",
            row,
        )
        self.connection.execute(
            """INSERT INTO article_changes
                   (change_key, page_id, revision_id, title, edited_at, read_at, stored_at)
               VALUES (%s, %s, %s, %s, now(), now(), now())""",
            (uuid.uuid4().hex, row["page"], revision, title),
        )

    def apply(self, page: int = PAGE, *, recompute: bool = False) -> Applied:
        return apply_page(
            self.connection, page, self.embedders.get, count_tokens, recompute=recompute
        )

    def seen(self) -> list[str]:
        """What the active version's model read since the last call."""
        texts = self.embedders[SMALL.name].seen
        self.embedders[SMALL.name].seen = []
        return texts

    def one(self, query: str, *values: object) -> tuple:
        return self.connection.execute(query, values).fetchone()

    def fingerprint(self) -> tuple:
        """Everything search reads, so that two of them show whether anything changed."""
        return self.one(
            """SELECT (SELECT md5(string_agg(p::text, '' ORDER BY id)) FROM places p),
                      (SELECT md5(string_agg(p::text, '' ORDER BY id)) FROM passages p),
                      (SELECT md5(string_agg(v::text || v.xmin::text, '' ORDER BY passage_id))
                       FROM passage_vectors_1 v)"""
        )


@pytest.fixture
def desk(database: psycopg.Connection, dump: Path) -> Desk:
    load(dump, count_tokens, database)
    return Desk(database)


def test_a_new_page_joins_the_hierarchy(desk: Desk) -> None:
    desk.edit()
    applied = desk.apply()
    assert (applied.outcome, applied.changes_searchable) == ("updated", 1)
    assert applied.vectors_written == applied.passages_written == len(desk.seen()) > 2
    kind, country, breadcrumb, latitude = desk.one(
        "SELECT kind, country, breadcrumb, latitude FROM places WHERE page_id = %s", PAGE
    )
    assert (kind, country, latitude) == ("city", "Djibouti", 11.5)
    assert breadcrumb.endswith("Djibouti > Testville")
    assert iv.count_missing(desk.connection, desk.active) == 0


def test_only_the_changed_passage_is_embedded(desk: Desk) -> None:
    desk.edit()
    desk.apply()
    desk.seen()
    desk.edit(TEXT.replace("Fish by the harbour", "Goat in the market"), revision=101)
    applied = desk.apply()
    assert (applied.passages_written, applied.passages_deleted) == (1, 1)
    [text] = desk.seen()
    assert "Goat in the market" in text


def test_the_same_request_twice_changes_nothing(desk: Desk) -> None:
    desk.edit()
    desk.apply()
    before = desk.fingerprint()
    desk.seen()
    again = desk.apply()
    assert (again.outcome, desk.seen(), desk.fingerprint()) == ("unchanged", [], before)


def test_an_older_revision_does_not_replace_a_newer_one(desk: Desk) -> None:
    desk.edit(revision=200)
    desk.apply()
    before = desk.fingerprint()
    desk.edit("Nothing here. {{usablecity}} {{IsPartOf|Djibouti}}", revision=150)
    assert desk.apply().changes_searchable == 1
    assert desk.fingerprint() == before

    # The stored passages still get what they lack.
    desk.connection.execute("DELETE FROM passage_vectors_1")
    assert desk.apply().vectors_written > 1


@pytest.mark.parametrize(
    "state",
    [
        {"deleted": True, "text": ""},
        {"text": "#REDIRECT [[Djibouti]]"},
        {"text": "{{disamb}}"},
        {"namespace": 2},
    ],
)
def test_a_page_that_is_no_article_any_more_leaves_search(desk: Desk, state: dict) -> None:
    before = desk.fingerprint()
    desk.edit()
    desk.apply()
    desk.edit(revision=101, **state)
    applied = desk.apply()
    assert (applied.outcome, applied.changes_searchable) == ("removed", 1)
    assert desk.fingerprint() == before
    assert desk.apply().outcome == "not_a_place"


def test_every_live_version_gets_the_vectors(desk: Desk) -> None:
    building = iv.create_version(desk.connection, LARGE)
    retired = build(desk.connection, SMALL)
    desk.connection.execute(
        "UPDATE index_versions SET status = 'retired' WHERE id = %s", (retired.id,)
    )
    desk.edit()
    applied = desk.apply()
    counts = [
        desk.one(
            f"""SELECT count(*) FROM passage_vectors_{version.id} v JOIN passages p
                ON p.id = v.passage_id WHERE p.place_id = 'wv-{PAGE}'"""
        )[0]
        for version in (desk.active, building, retired)
    ]
    assert counts == [applied.passages_written, applied.passages_written, 0]


def test_a_version_that_joins_during_the_model_run_gets_the_vectors(desk: Desk) -> None:
    retired = build(desk.connection, LARGE)
    iv.retire(desk.connection, retired.id)
    embedder = desk.embedders[SMALL.name]
    embed = embedder.embed

    def interrupted(texts: Sequence[str]) -> Iterator[np.ndarray]:
        # The worker has already read the list of versions. This one was not to be filled then.
        embedder.embed = embed
        iv.finish_build(desk.connection, retired, "32MB")
        iv.activate(desk.connection, retired.id)
        return embed(texts)

    desk.edit()
    embedder.embed = interrupted
    assert desk.apply().outcome == "updated"
    assert iv.active_version(desk.connection).id == retired.id
    assert iv.count_missing(desk.connection, retired) == 0


def test_a_switch_waits_for_the_page_that_is_being_written(desk: Desk) -> None:
    second = build(desk.connection, LARGE)
    schema = desk.one("SELECT current_schema()")[0]
    with psycopg.connect(
        desk.connection.info.dsn,
        password=desk.connection.info.password,
        options=f"-c search_path={schema},public -c lock_timeout=200",
        autocommit=True,
    ) as operator:
        with desk.connection.transaction():
            assert updates._lock_versions(desk.connection, updates._Vectors(considered={1, 2}))
            with pytest.raises(psycopg.errors.LockNotAvailable):
                iv.activate(operator, second.id)
            # Search only reads, and goes on.
            assert iv.active_version(operator).id == desk.active.id
        iv.activate(operator, second.id)


def test_a_missing_model_stops_only_the_active_version(desk: Desk) -> None:
    iv.create_version(desk.connection, LARGE)
    del desk.embedders[LARGE.name]
    desk.edit()
    assert desk.apply().outcome == "updated"
    del desk.embedders[SMALL.name]
    desk.edit("New text. {{usablecity}}", revision=101)
    with pytest.raises(ModelMissingError):
        desk.apply()


def test_a_renamed_place_asks_for_what_is_below_it(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk.edit()
    desk.apply()
    child = {"page": PAGE + 1, "title": "Testville/Harbour"}
    desk.edit("Boats. {{usabledistrict}} {{IsPartOf|Testville}}", **child)
    desk.apply(PAGE + 1)

    desk.edit(title="Newtown", revision=101)
    assert desk.apply().children_refreshed == 1
    topic, payload = desk.one("SELECT topic, payload FROM outbox")
    change = PageChange.FromString(bytes(payload))
    assert (topic, change.kind, change.page_id) == (
        "wikivoyage.page-changes", PageChange.KIND_REFRESH, PAGE + 1,
    )  # fmt: skip

    # The child still names its parent by the old title, which is a redirect now.
    desk.apply(PAGE + 1)
    assert desk.one("SELECT breadcrumb FROM places WHERE page_id = %s", PAGE + 1)[0].endswith(
        "Djibouti > Newtown > Testville/Harbour"
    )

    monkeypatch.setattr(updates, "MAX_DESCENDANTS", 0)
    desk.edit(title="Oldtown", revision=102)
    assert desk.apply().children_refreshed == 0


def test_an_edit_during_the_model_run_wins(desk: Desk) -> None:
    desk.edit()
    embedder = desk.embedders[SMALL.name]
    embed = embedder.embed

    def interrupted(texts: Sequence[str]) -> Iterator[np.ndarray]:
        embedder.embed = embed
        desk.edit(TEXT.replace("Fish", "Goat"), revision=101)
        return embed(texts)

    embedder.embed = interrupted
    assert desk.apply().changes_searchable == 2
    revision, text = desk.one(
        """SELECT v.revision_id, string_agg(p.text, ' ') FROM article_versions v
           JOIN passages p USING (place_id) WHERE v.place_id = %s GROUP BY 1""",
        f"wv-{PAGE}",
    )
    assert revision == 101
    assert "Goat" in text
    assert "Fish" not in text


def test_a_failure_in_the_transaction_leaves_everything(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = desk.fingerprint()
    desk.edit()

    def fail(*_: object) -> int:
        raise RuntimeError("killed")

    with monkeypatch.context() as patch:
        patch.setattr(updates, "_mark_searchable", fail)
        with pytest.raises(RuntimeError):
            desk.apply()
    assert desk.fingerprint() == before
    assert desk.apply().outcome == "updated"


def test_a_backfill_fills_gaps_and_a_recompute_checks_all(desk: Desk) -> None:
    [page], [total] = (
        desk.one("SELECT page_id FROM places WHERE title = 'Bauchi'"),
        desk.one("SELECT count(*) FROM passages WHERE title = 'Bauchi'"),
    )
    assert desk.apply(page).texts_embedded == 0
    desk.connection.execute(
        """DELETE FROM passage_vectors_1 WHERE passage_id =
           (SELECT id FROM passages WHERE title = 'Bauchi' LIMIT 1)"""
    )
    assert desk.apply(page).vectors_written == 1
    checked = desk.apply(page, recompute=True)
    assert (checked.texts_embedded, checked.vectors_written) == (total, 0)
    assert desk.apply(404).outcome == "not_a_place"


class FakeRecord:
    def __init__(self, value: bytes) -> None:
        self._value = value

    def error(self) -> None:
        return None

    def topic(self) -> str:
        return EMBEDDING_REQUESTS

    def partition(self) -> int:
        return 2

    def offset(self) -> int:
        return 7

    def key(self) -> bytes:
        return b"5"

    def value(self) -> bytes:
        return self._value

    def headers(self) -> list[tuple[str, bytes]]:
        return [("traceparent", b"00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01")]


class FakeKafka:
    """The consumer and the producer in one."""

    def __init__(self, *values: bytes) -> None:
        self.records = [FakeRecord(value) for value in values]
        self.committed = 0
        self.produced: list[tuple[str, bytes]] = []
        self.on_empty: Callable[[], None] = lambda: None
        self.refusals = 0
        self.unanswered: list[Callable[[KafkaError | None, None], None]] = []

    def subscribe(self, topics: list[str]) -> None:
        assert topics == [EMBEDDING_REQUESTS]

    def poll(self, _: float) -> FakeRecord | None:
        if self.records:
            return self.records.pop(0)
        self.on_empty()
        return None

    def commit(self, **_: object) -> None:
        self.committed += 1

    def close(self) -> None:
        pass

    def produce(
        self,
        topic: str,
        *,
        value: bytes,
        on_delivery: Callable[[KafkaError | None, None], None],
        **_: object,
    ) -> None:
        self.unanswered.append(on_delivery)
        if not self.refusals:
            self.produced.append((topic, value))

    def flush(self, _: float) -> int:
        # As in librdkafka, a refused message leaves the queue like a delivered one.
        while self.unanswered:
            error = KafkaError(KafkaError.UNKNOWN_TOPIC_OR_PART) if self.refusals else None
            self.refusals = max(self.refusals - 1, 0)
            self.unanswered.pop()(error, None)
        return 0


def request(page: int) -> bytes:
    return EmbeddingRequest(
        reason=EmbeddingRequest.REASON_PAGE_CHANGED, page_id=page
    ).SerializeToString()


class FakeCount:
    """Deliveries of messages that never came before."""

    def __init__(self, before: int = 0, failures: int = 0) -> None:
        self.before = before
        self.failures = failures
        self.open = 0

    def begin(self, _: object) -> int:
        if self.failures:
            self.failures -= 1
            raise psycopg.errors.UndefinedTable("the migration has not run")
        self.open += 1
        return self.before + 1

    def end(self, _: object) -> None:
        self.open -= 1

    give_back = end


def run_worker(
    kafka: FakeKafka, apply: Callable[[int, bool], Applied], count: FakeCount | None = None
) -> list[float]:
    worker = Worker(kafka, kafka, apply, count or FakeCount(), NoOpTracer(), NoOpMeter("test"))
    waits: list[float] = []
    worker._sleep = waits.append
    kafka.on_empty = worker.stop
    worker.run()
    return waits


def test_a_page_that_always_fails_is_set_aside_and_the_next_goes_on() -> None:
    done: list[int] = []

    def apply(page: int, _: bool) -> Applied:
        if page == 5:
            raise ValueError("bad page")
        if page == 7:
            raise psycopg.errors.ProgramLimitExceeded("index row too large")
        done.append(page)
        return Applied("updated")

    kafka = FakeKafka(request(5), b"\xff", request(7), request(6))
    waits = run_worker(kafka, apply)
    assert (done, kafka.committed, len(waits)) == ([6], 4, 6)
    letters = [DeadLetter.FromString(value) for _, value in kafka.produced]
    first = letters[0]
    assert (first.error, first.attempts, first.offset) == ("ValueError: bad page", 3, 7)
    assert first.value == request(5)
    assert first.headers["traceparent"].startswith("00-0af7")


def test_a_refused_dead_letter_is_sent_again() -> None:
    kafka = FakeKafka(b"\xff")
    kafka.refusals = 2
    waits = run_worker(kafka, lambda *_: Applied("updated"))
    # Two waits between the three attempts to read it, and two for the refusals.
    assert (len(kafka.produced), kafka.committed, len(waits)) == (1, 1, 4)


def test_an_outage_is_waited_out() -> None:
    failures = [psycopg.OperationalError("database is starting")] * 9

    def apply(_: int, __: bool) -> Applied:
        if failures:
            raise failures.pop()
        return Applied("updated")

    kafka = FakeKafka(request(5))
    waits = run_worker(kafka, apply)
    assert (kafka.committed, kafka.produced, len(waits)) == (1, [], 9)
    assert max(waits) <= 72


def test_a_message_that_workers_died_with_is_not_tried_again() -> None:
    def apply(_: int, __: bool) -> Applied:
        raise AssertionError("the page was touched")

    kafka, count = FakeKafka(request(5)), FakeCount(before=3)
    assert run_worker(kafka, apply, count) == []
    ((_, value),) = kafka.produced
    letter = DeadLetter.FromString(value)
    assert (letter.attempts, letter.value) == (3, request(5))
    assert letter.error.startswith("WorkerDiedError")
    assert (kafka.committed, count.open) == (1, 0)


def test_a_count_that_fails_is_no_fault_of_the_page() -> None:
    kafka, count = FakeKafka(request(5)), FakeCount(before=2, failures=8)
    waits = run_worker(kafka, lambda *_: Applied("updated"), count)
    assert (kafka.committed, kafka.produced, len(waits), count.open) == (1, [], 8, 0)


def test_deliveries_are_counted_in_the_database(database: psycopg.Connection) -> None:
    deliveries = Deliveries(address_of(database))
    first = FakeRecord(b"")
    assert [deliveries.begin(first) for _ in range(3)] == [1, 2, 3]
    deliveries.give_back(first)
    assert deliveries.begin(first) == 3
    # Another connection sees the same count, as the next worker would.
    other = Deliveries(address_of(database))
    assert other.begin(first) == 4
    other.close()
    database.execute("UPDATE message_deliveries SET delivered_at = now() - interval '2 days'")
    assert deliveries.begin(first) == 1
    deliveries.end(first)
    deliveries.close()
    assert database.execute("SELECT count(*) FROM message_deliveries").fetchone() == (0,)


def address_of(database: psycopg.Connection) -> str:
    schema = database.execute("SELECT current_schema()").fetchone()[0]
    return f"{os.environ['TRAVELAMULET_POSTGRES_TEST_DSN']}&options=-csearch_path%3D{schema}"


# A worker in a process of its own. Page 666 ends it with the signal that the kernel sends when
# memory runs out.
DOOMED_WORKER = """
import os, signal, sys
from confluent_kafka import Consumer, Producer
from opentelemetry.metrics import NoOpMeter
from opentelemetry.trace import NoOpTracer
from travelamulet_ai.updates import worker as module
from travelamulet_ai.updates.apply import Applied
from travelamulet_ai.updates.deliveries import Deliveries

brokers, database, topic, letters = sys.argv[1:]
module.EMBEDDING_REQUESTS, module.DEAD_LETTERS = topic, letters

def apply(page, _):
    print("page", page, flush=True)
    if page == 666:
        os.kill(os.getpid(), signal.SIGKILL)
    worker.stop()
    return Applied("updated")

consumer = Consumer({
    "bootstrap.servers": brokers, "group.id": topic, "auto.offset.reset": "earliest",
    "enable.auto.commit": False,
    # The next process takes the place of the dead one at once.
    "group.instance.id": "worker", "session.timeout.ms": 45000,
})
producer = Producer({"bootstrap.servers": brokers})
worker = module.Worker(
    consumer, producer, apply, Deliveries(database), NoOpTracer(), NoOpMeter("test")
)
worker.run()
"""


def test_a_page_that_kills_the_process_is_set_aside(database: psycopg.Connection) -> None:
    brokers = os.environ.get("TRAVELAMULET_KAFKA_TEST_BROKERS")
    if not brokers:
        pytest.skip("TRAVELAMULET_KAFKA_TEST_BROKERS is not set")
    topic = f"requests-{uuid.uuid4().hex}"
    letters = f"{topic}-letters"
    admin = AdminClient({"bootstrap.servers": brokers})
    for future in admin.create_topics([NewTopic(topic, 1, 1), NewTopic(letters, 1, 1)]).values():
        future.result(10)
    producer = Producer({"bootstrap.servers": brokers})
    for page in (666, 5):
        producer.produce(topic, value=request(page))
    assert producer.flush(10) == 0

    command = [
        sys.executable, "-I", "-c", DOOMED_WORKER, brokers, address_of(database), topic, letters,
    ]  # fmt: skip
    runs = [
        subprocess.run(command, capture_output=True, text=True, timeout=60, check=False)  # noqa: S603
        for _ in range(4)
    ]

    # Three die, and the fourth leaves the page alone and goes on with the next.
    assert [run.returncode for run in runs] == [-signal.SIGKILL] * 3 + [0], runs[-1].stderr
    assert [run.stdout.split("\n")[:-1] for run in runs] == [["page 666"]] * 3 + [["page 5"]]
    reader = Consumer(
        {"bootstrap.servers": brokers, "group.id": letters, "auto.offset.reset": "earliest"}
    )
    reader.subscribe([letters])
    found = reader.poll(30)
    reader.close()
    assert found is not None
    letter = DeadLetter.FromString(found.value())
    assert (letter.value, letter.offset, letter.attempts) == (request(666), 0, 3)
    assert database.execute("SELECT count(*) FROM message_deliveries").fetchone() == (0,)


def test_a_request_through_a_real_broker() -> None:
    brokers = os.environ.get("TRAVELAMULET_KAFKA_TEST_BROKERS")
    if not brokers:
        pytest.skip("TRAVELAMULET_KAFKA_TEST_BROKERS is not set")
    admin = AdminClient({"bootstrap.servers": brokers})
    if EMBEDDING_REQUESTS not in admin.list_topics(timeout=10).topics:
        for future in admin.create_topics([NewTopic(EMBEDDING_REQUESTS, 4, 1)]).values():
            future.result(10)
    page = uuid.uuid4().int % 10**12
    producer = Producer({"bootstrap.servers": brokers})
    producer.produce(EMBEDDING_REQUESTS, key=str(page), value=request(page))
    assert producer.flush(10) == 0

    consumer = Consumer(
        {
            "bootstrap.servers": brokers,
            "group.id": uuid.uuid4().hex,
            "auto.offset.reset": "earliest",
            "enable.auto.commit": False,
        }
    )
    seen: list[int] = []

    def apply(found: int, _: bool) -> Applied:
        seen.append(found)
        if found == page:
            worker.stop()
        return Applied("updated")

    worker = Worker(consumer, producer, apply, FakeCount(), NoOpTracer(), NoOpMeter("test"))
    worker.run()
    assert page in seen
