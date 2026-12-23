---
title: "Live updates"
description: "How an edit on Wikivoyage reaches search"
order: 7
---

# Live Updates

An edit on Wikivoyage becomes searchable without a new load of the whole guide. The parts
talk through Kafka.

## Kafka

One broker, Apache Kafka 4.3 in KRaft mode, on the node that keeps data
(`deploy/platform/kafka`). Kubernetes reaches it at `kafka.platform:9092`; nothing outside
the cluster can. It has no passwords: a NetworkPolicy lets in the application's namespace
and KEDA.

| Topic | Holds | Key | Partitions | Kept |
| --- | --- | --- | --- | --- |
| `wiki.edits` | Every event of Wikimedia's recent-change feed, all wikis | wiki and title | 3 | 1 day, 3 GiB |
| `wikivoyage.page-changes` | Articles of English Wikivoyage that changed | title | 1 | 7 days, 64 MiB |
| `wikivoyage.embedding-requests` | Pages whose passages and vectors need work | page id | 4 | 7 days, 256 MiB |
| `wikivoyage.dead-letters` | Messages that failed three times | the original key | 1 | 30 days, 64 MiB |

`internal/events/topics.go` holds these settings with the reasons, and `pipeline topics`
makes the broker match. The size limits are the only thing that keeps the disk from filling:
the `local-path` volumes of k3s do not enforce their size. All topics together can take
3.7 GB. Automatic topic creation is off, so a misspelled name is an error.

### Choices

- **Plain files, not the Strimzi operator.** The operator asks for 384 MiB before it runs a
  broker, and its topic operator for more. It earns that with rolling upgrades across brokers,
  certificates, and rebalancing. One broker has none of these. With three brokers I would use it.
- **The JVM image, not `kafka-native`.** The native one is smaller, and the project calls it
  experimental.
- **An acknowledged message can wait a second for the disk** in `wiki.edits`. The other topics
  wait for the disk each time, because no second broker has a copy. That is slow with many
  messages and costs nothing with a few each minute.
- **`cleanup.policy=delete`, not `compact`.** Compaction keeps the newest message of each key
  for ever. The database already holds each page's newest state.

**One broker means no failover.** While it is down nothing moves, and afterwards everything
continues where it was. Losing its disk loses what was not processed yet.

## Reading The Feed

`pipeline read` keeps one connection to
[Wikimedia's EventStreams](https://wikitech.wikimedia.org/wiki/Event_Platform/EventStreams_HTTP_Service)
and copies each event to `wiki.edits`. It leaves out the editor's name and address, and
Wikimedia's artificial "canary" events.

**Nothing is missed:**

1. Every event carries an id, and the feed continues from the one it gets as `Last-Event-ID`. It
   remembers at least a week. The id is a time in milliseconds, and events can share one, so the
   reader asks for five seconds before the last event. Without that, one event was skipped at one
   of the first nine reconnects.
2. Every five seconds the reader waits until Kafka has acknowledged everything, and then saves
   the id of five seconds before in the table `stream_positions`. So the saved place is never
   ahead of Kafka, not even when a power cut takes what was not on the disk yet.
3. After a crash the reader continues from the saved place. About ten seconds of events come
   twice, which is harmless: the next step recognises them.
4. A normal stop saves the exact place.

**How we would notice:** each event also has its offset in Wikimedia's own Kafka, and those have
no holes. The reader counts every hole in `travelamulet.feed.missed`, also across a restart.

**Politeness.** One connection, with a User-Agent that links to this repository. The Deployment
stops the old reader before it starts the new one. Wikimedia closes each connection after 15
minutes, and the reader comes back after a second. When it cannot connect it waits longer each
time, up to two minutes. After `429` or `403` it waits as long as the server says, or
five minutes.

The place is in PostgreSQL and not in Kafka. Kafka could store it in one transaction with the
events, and repeats would disappear. But the next step has to survive repeats anyway, so that
would only add a second mechanism.

## From An Edit To A Request

`pipeline filter` runs two consumers.

**The first** reads `wiki.edits` and copies what concerns an article of English Wikivoyage to
`wikivoyage.page-changes`: edits, new pages, moves, deletions, and restores. Talk pages, users'
drafts, and categories are left out.

**The second** reads `wikivoyage.page-changes`, asks Wikivoyage for the page, and writes three
things in **one database transaction**:

| Table | What |
| --- | --- |
| `article_changes` | The change, once: its key is `rev:<revision>` or `log:<log id>` |
| `article_sources` | The page's newest text, or that it is deleted. An older revision never replaces a newer one |
| `outbox` | The message "embed this page" |

It commits its place in Kafka after the transaction. A crash in between brings the message
again, the key is already there, and nothing happens.

- **An edit** is fetched at its own revision, and not at all when we have a newer one.
- **A move, deletion, or restore** only says that something happened to a title. The consumer
  asks what is true now, by page id where it knows one. So the order of such events does not
  matter, and deleting the redirect that a move left behind does not delete the moved page.
- **Politeness:** one request at a time, at most one a second, compressed, with `maxlag=5`, so
  Wikivoyage can refuse us while its own databases are behind. `Retry-After` is followed.

`pipeline relay` sends the outbox. Each second it locks up to 200 unsent rows with
`FOR UPDATE SKIP LOCKED`, sends them, marks them, and commits. Killed after sending and before the
commit, it sends them again. Sent rows are deleted after a day.

### Why An Outbox

The text and the message must both exist or neither. Writing to PostgreSQL and then to Kafka
can stop in between, and then a page is never embedded and nobody knows. With the outbox there
is only one write, to one database, and the relay repeats the second step until it works.

- **Two-phase commit** would also do it: both systems first promise to commit and then commit.
  It is needed when two databases must change together and neither can wait. Its price is that a
  coordinator that dies between the phases leaves locks behind. Here there is one database, and
  Kafka can wait.
- **Debezium** reads the outbox from PostgreSQL's log instead of asking each second. It is faster
  and costs the database less, and it needs Kafka Connect, another JVM of about 1 GB, and a
  replication slot that keeps the log for ever while Debezium is down. For one message every two
  minutes a query each second on a partial index is cheaper. I would switch when many services have
  outboxes, or when messages must leave within milliseconds.
- **Kafka's transactions** cover reads and writes within Kafka and not PostgreSQL.

### An Edit's Summary

Editors describe their edits in free text. `internal/pipeline/note.go` turns it into the section
and a note, before it reaches `wikivoyage.page-changes` or the database:

1. The part between `/*` and `*/` at the start is the section.
2. **No note at all** when the editor was not signed in, or when the text names an account or an
   address: `User:`, `Special:`, `@`, an IP address, or a temporary account. These are mostly "reverted
   edits by", which says something about a person and nothing about the place.
3. HTML entities are decoded three times, so that hidden markup becomes visible to the next step.
4. Comments, templates, HTML tags, and web addresses are removed. Links keep their label.
5. What is left of `[ ] { } < > |` is removed, and so are control characters and the invisible
   ones that turn text around.
6. One line, at most 200 characters. Without a single letter it is empty.

The result is plain text. It must still be shown as text and never as HTML, and never be given to a
model. **What this cannot do is judge the words:** a signed-in editor can write something rude, and
it is shown until 90 days have passed or someone deletes the row in `article_changes`. The raw topic
holds the original text for a day.

## The Worker

`python -m travelamulet_ai.updates` runs in the AI service's image, so an edit is cleaned, split,
and embedded by the same code as the full load. For each request it:

1. Reads the page's newest text from `article_sources`. The request holds only the page id, so an
   old request is as good as a new one.
2. Cleans and splits it, and works out the parent, the country, and the breadcrumb.
3. Runs the model over the passages that have no vector yet. A passage's id is made from its text,
   so a passage that did not change is found and left alone.
4. Writes everything in **one transaction**: the place, the passages that are new, the removal of
   those that are gone, the vectors, and the time at which the change became searchable. It first
   locks the page's row in `article_sources`. If the text changed while the model ran, it starts again.

It commits its place in Kafka after that. The model runs before the transaction, because locks
should not wait for it.

- **Which index versions:** every one that is `building`, `ready`, or `active`. A version whose model
  is not in the image is skipped with an error in the log, except the active one. `embed build` fills
  the gaps before it can be activated.
- **A page that is no article any more** (deleted, a redirect, a disambiguation page, moved to a
  user's drafts) loses its row in `places`, and passages, vectors, and climate go with it.
- **A renamed or moved region** changes the breadcrumb of everything below it, and so the text the
  model reads. The worker asks for the articles directly below it, and they do the same. With more
  than 300 articles below, nothing is asked, so that one bad edit to "Europe" does not embed half the
  guide twice. Those wait for the next full load.
- **A parent named by a redirect** keeps the parent it had. Only the full load knows redirects.
- **Vandalism** becomes searchable as fast as a good edit, and so does its removal. Text that speaks
  to a language model is flagged as in the full load.

### None, One, Or Two

[KEDA](https://keda.sh) asks Kafka every 10 seconds how many requests wait. One is enough to start
a worker, more than 50 for each worker start the second, and after five minutes with none the last
one stops. Two is the most that the node has memory for.

**When I would not:** a worker that is needed every few minutes can just as well stay. Scaling to
zero saves about 350 MB on a laptop here. With a large model, or a GPU by the hour, it saves money.

### Embedding Many Pages Again

```bash
kubectl -n travelamulet exec deploy/pipeline-relay -- ./pipeline reembed                    # what it would do
kubectl -n travelamulet exec deploy/pipeline-relay -- ./pipeline reembed --pages 100 --apply
```

It sends one request for each page. Without `--recompute` a page costs little unless an index
version lacks its vectors, which is what a change of model needs: create the new version, run this,
and the workers fill it. With `--recompute` every passage goes through the model, and a vector is
written only when it differs, because each write adds an entry to the index.

Edits wait behind such a run, because they share the topic. For a run of hours I would give edits a
topic of their own.

## When Something Fails

- **A message that is at fault itself** (unreadable, a value the database refuses, or a page our code
  cannot handle) is tried three times, after 2 and 4 seconds, and then goes to `wikivoyage.dead-letters` with the error. What is
  behind it goes on.
- **Everything else** (Wikivoyage, PostgreSQL, or Kafka is away) is tried for ever, at most a minute
  apart. Setting these messages aside would only move them all to another topic.
- **Not covered:** a page that kills the worker's process, for example by using up its memory. The
  attempts are counted in memory, so it would be tried for ever, and its partition would stand still.
  MediaWiki's limit of 2 MB for a page makes this unlikely. The lag would show it.

## Operating

Kafka's own tools start a second JVM inside the broker's memory limit. Use ours:

```bash
kubectl -n travelamulet exec deploy/pipeline-relay -- ./pipeline lag
kubectl -n travelamulet exec deploy/pipeline-relay -- ./pipeline dead-letters            # list
kubectl -n travelamulet exec deploy/pipeline-relay -- ./pipeline dead-letters --replay   # send again
```

Each dead letter is replayed once: the consumer group `dead-letter-replay` remembers the place.

**After an outage longer than the feed remembers** (a week at least), or to close the gap between a
dump and the first day of the live updates, load a newer dump: [Search data](search-data.md#commands).
A dump never overwrites a page that has a later revision. It does bring back a page that was deleted
after the dump was made.

| To | Do |
| --- | --- |
| Stop reading Wikimedia | Set `replicas: 0` for `pipeline-reader` in `deploy/base/pipeline.yaml` and merge. It continues where it was, for at least a week |
| Stop asking Wikivoyage | The same for `pipeline-filter`. The changes wait in Kafka for a day |
| Stop sending requests | The same for `pipeline-relay`. The outbox grows |
| Stop the workers | `kubectl -n travelamulet annotate scaledobject embedding-worker autoscaling.keda.sh/paused-replicas=0`. To go on, the same with `autoscaling.keda.sh/paused-replicas-` |

## Messages

`events/travelamulet/events/v1/events.proto` defines them as Protobuf, and `make events`
generates the Go code (`internal/events/eventsv1`) and the Python code
(`ai/src/travelamulet_ai/generated`). Both are checked in, so a build needs no generator.

Every message has the header `schema` with its full name and `traceparent` with its trace.

**Changing a message:**

- **Add** a field with a new number. Old readers skip it, and new readers see it unset in old
  messages, so "unset" has to mean something sensible.
- **Remove** a field by deleting it and writing `reserved` with its number and name.
- **Never** change a field's number, type, or meaning, and never reuse a number.
- **Readers before writers:** a reader treats an enum value it does not know as a message it
  cannot handle, so deploy the reader first.
- **A change that cannot follow these rules** is a new package `v2` and a new topic. Both run
  until the old topic is empty.

CI compares the file with the one on `main` (`make events-check`) and fails on a break.

There is no schema registry. It pays off when teams that do not share a repository publish to
one topic. Here one pull request changes every reader and writer, and CI sees them all.
