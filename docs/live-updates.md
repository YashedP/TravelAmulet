---
title: "Live updates"
description: "How an edit on Wikivoyage reaches search"
order: 7
---

# Live Updates

An edit on Wikivoyage becomes searchable without a new load of the whole guide. The parts
talk through Kafka.

```text
 Wikimedia's feed: every edit of every wiki, about 41 a second
        │ one connection
        ▼
 pipeline read ─────────────► wiki.edits                      its place: stream_positions
                                  │
 pipeline filter                  ▼
   choose ◄───────────────────────┘
      └─────────────────────► wikivoyage.page-changes ◄───────────────┐
   fetch ◄────────────────────────┘                                   │
      │  asks Wikivoyage for the text                                 │ articles below
      ▼                                                               │ a renamed place
 ┌─ one transaction ─────────────────────────────┐                    │
 │ article_changes · article_sources · outbox    │                    │
 └───────────────────────────────────┬───────────┘                    │
 pipeline relay ◄────────────────────┘                                │
      └─────────────────────► wikivoyage.embedding-requests           │
                                  │                                   │
 worker, 0 to 2 (Python) ◄────────┘                                   │
      ▼                                                               │
 ┌─ one transaction ───────────────────────────────────────┐          │
 │ places · passages · vectors · searchable_at · outbox ───┼──────────┘
 └─────────────────────────────────────────────────────────┘
      after three failures ──► wikivoyage.dead-letters
```

## What Is Promised

- **Every part delivers at least once.** It remembers its place only after its work is stored, so a
  crash repeats work and loses none.
- **Doing it again changes nothing.** A change has a unique key, a text has a revision number, and a
  passage's id is made from its text. So the database ends as if each edit had arrived once.
- **Exactly once is claimed for that end state in PostgreSQL and for nothing else.** Messages are sent
  twice, Wikivoyage is asked twice, and the model can read a passage twice.
- **Order does not matter.** The worker reads a page's newest state and not the message's.
- **Not promised:** surviving the loss of the machine with Kafka and PostgreSQL. There is one copy of each.

## Why Kafka

**Wikivoyage alone does not need it.** It has about 650 edits a day. A job table in PostgreSQL and one
program would do, with less memory and fewer parts. Two things give Kafka work here:

- **The whole feed.** Wikimedia can only be asked for every edit of every wiki, about four million a day.
  The reader stores all of them at once, and slower readers follow at their own speed, or start
  again from yesterday, without a second connection to Wikimedia.
- **A change of model** asks for all of the nearly 33,000 pages again, while edits keep coming.

**When I would not use it:** with only Wikivoyage's edits, with one reader that keeps up, and with
nobody who wants to read the past again. Then a table with `FOR UPDATE SKIP LOCKED`, which the outbox
here already is, does the job.

## Measured

On 23 December 2026, on the cluster, during the first hours of operation.

| From an edit until search finds it | |
| --- | --- |
| Four hours without tests, 20:58 to 01:08 UTC | 61 changes. **Half within 7 seconds, 95% within 16, the slowest 24** |
| Where that time goes, on average over the first two hours | 3.5 s until Wikimedia's feed brings it, 0.3 s to fetch and store it, 4.6 s for the outbox, a worker's start, and the model |
| With the failure tests, 19:36 to 22:59 UTC | 42 edits. The slowest took 119 seconds: PostgreSQL was down |
| Complete? | Wikivoyage's own list had 76 edits in the first six hours. All 76 are here |

A quiet evening before a holiday: about 15 edits an hour. The target is 10 minutes.

| The whole feed | |
| --- | --- |
| Events | 41 a second over 3 h 40 min, so about 3.5 million a day |
| `wiki.edits` on disk | 225 bytes an event, compressed. 187 MB after 5 h 54 min, so **about 0.8 GB for a day**, of 3.2 allowed. A full day was not measured |
| Kafka's other topics | 35 MB, most of it the places of the consumers |

| Memory, MiB | Highest seen in 4 hours | Limit | Node |
| --- | --- | --- | --- |
| Kafka | 421, and 405 of it cannot be taken back | 900 | `amulet` |
| Reader, filter, relay | 26 + 34 + 28 | 60 + 60 + 50 | `amulet` |
| KEDA, two parts | 96 + 73 | 150 + 100 | `arch` |
| A worker | 369 with the model, 65 without | 600 then, 800 since it can hold two models | `arch` |

Of `amulet`'s 4.9 GB, 2.2 were available at the end.

| 10,000 requests from zero workers | |
| --- | --- |
| First run | 0 workers at 20:01:57, 2 five seconds later, everything done after 8 min 46 s, 1 worker at 20:11, and 0 at 20:15. Nobody touched it |
| After a leak was fixed that this run showed | Done in under 4 minutes, with a deploy in the middle |
| What a request cost | These pages were complete, so each was only checked. The model did not run |
| With the model | 150 pages with 2,290 passages in 256 s with one or two workers: about 9 passages a second. **Embedding all 402,824 passages again would take about 12 hours**. The Mac's GPU needs half an hour |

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

**What the senders ask for:** the acknowledgement of every copy that is in sync (`acks=all`),
idempotence, and retries without an end in Go. With one broker, "every copy" is one. How many copies a
topic gets, and how many must be in sync, is the broker's setting and not the application's.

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
continues where it was. Losing its disk loses what was not processed yet. What would change with three is
tested, on a laptop only: [Kafka failover test](kafka-failover-test.md).

## Reading The Feed

`pipeline read` keeps one connection to
[Wikimedia's EventStreams](https://wikitech.wikimedia.org/wiki/Event_Platform/EventStreams_HTTP_Service)
and copies each event to `wiki.edits`. It leaves out the editor's name and address, and
Wikimedia's artificial "canary" events.

**Nothing is missed:**

1. Every event carries an id, and the feed continues from the one it gets as `Last-Event-ID`. It
   remembers at least a week. The id is a time in milliseconds, and events can share one, so the
   reader asks for five seconds before the last event. Without that, one event was skipped at one
   of the first nine reconnects. With it, none was at the next 13.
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

Whether a bot made the edit goes along as `bot`: the feed's own flag, or `#IABot` in the summary, looked for
before anything is removed.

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

- **Which index versions:** every one that is `building`, `ready`, or `active`. Before it writes, the worker
  looks again whether [a version has joined](search-data.md#one-table-per-index-version). A version whose model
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
  behind it goes on. When Kafka refuses the dead letter itself, the worker sends it again and does not go on.
- **Everything else** (Wikivoyage, PostgreSQL, or Kafka is away) is tried for ever, at most a minute
  apart. Setting these messages aside would only move them all to another topic.
- **A page that kills the worker's process,** for example by using up its memory. No code of ours runs then,
  so the count is outside the process: before it touches a page, the worker adds one in the table
  `message_deliveries`, and it deletes the row when the page is done. The fourth worker that gets a
  message sets it aside without touching the page, about two minutes after the first died. A worker that
  is told to stop takes its count back. A row older than a day counts as none. Restarts for other
  reasons rarely hit the same message three times; if they do, the replay brings it back.
- **Only the worker counts this way.** The Go processes do too little with a page to die from it.

### Failure Tests

Done on the cluster on 23 December 2026, with the real feed running. "Killed" means
`kubectl delete --force --grace-period=0`, which gives a process up to two seconds and then ends it.

| What was done | Lost | Done twice | Back to normal |
| --- | --- | --- | --- |
| **Relay killed between sending and marking.** 2,000 rows in the outbox; a lock held the relay after it had sent the first 200 | 0 of 2,000 | 200 messages sent twice, nothing changed by it | The next relay went on within seconds, and the 200 went out again when the lock was gone |
| **Relay killed three times** with 5,000 rows waiting. It never got to send in between | 0 of 5,000 | 0 | 3 seconds for each start |
| **Both workers killed inside a transaction** that had already written a new page. A lock held it before its last statement | 0. Nobody saw half a page, before or after | The page was split and embedded again | 47 seconds. Most of it was Kafka's session timeout of 45 seconds. With 20 it took 22 |
| **Kafka restarted normally** | 0 | 0 | Listening again after about 5 seconds |
| **Kafka killed** | 0 | 0 | 19 seconds |
| **Reader and filter killed** | 0 | 0: the two seconds were enough to save the exact place | 5 seconds |
| **An edit delivered twice at every step,** and an edit older than the stored one | - | No passage, vector, or text changed. The older edit was added to the list of changes | - |
| **A page that always fails,** made with a trigger in the database | 0 | - | Set aside after 9 seconds and three attempts. The next request in its partition was handled. After the trigger was gone, the replay worked |
| **A page that kills the worker's process,** in a test with a real broker and database: each worker ended itself with `SIGKILL` on that page | 0 | The page was begun 3 times | The fourth worker set the page aside and handled the next one |
| **PostgreSQL ran out of memory and was killed.** Not planned: a query of the tester joined every passage into one text | 0 | - | Accepting connections after 1 second. An edit of that moment was searchable after 119 seconds instead of about 10. Now [only the query would fail](platform.md#limits-in-the-database) |

"Lost 0" for Kafka and the reader comes from Wikimedia's own offsets: 118,556 in a row were in
`wiki.edits`, but for the one canary event that is left out on purpose. Two of them were there twice,
from normal restarts. The hole at a reconnect, [described above](#reading-the-feed), came an hour later.

**What these tests do not show:**

- **The loss of a machine or a disk.** Everything ran on one broker and one database, and a killed
  process leaves the system's file cache alone. A power cut does not. The settings for that case are
  explained above and were not tested.
- **A broker's failover.** There is no second broker. [A test with three temporary brokers](kafka-failover-test.md)
  shows what the pipeline's settings would do.
- **A long outage.** Kafka was away for seconds. Later it was away for 16 minutes, and Wikimedia for 20, also
  [without a loss](failure-drills.md).
- **An end without any notice on the cluster.** The reader was ended with `kill -9` on a developer's
  machine, against the real feed: it repeated a few seconds and had no hole. For the relay and the worker,
  the tests in the repository break off at the same place in the code.

## Operating

Kafka's own tools start a second JVM inside the broker's memory limit. Use ours:

```bash
kubectl -n travelamulet exec deploy/pipeline-relay -- ./pipeline lag
kubectl -n travelamulet exec deploy/pipeline-relay -- ./pipeline dead-letters            # list
kubectl -n travelamulet exec deploy/pipeline-relay -- ./pipeline dead-letters --replay   # send again
```

Each dead letter is replayed once: the consumer group `dead-letter-replay` remembers the place.

### Closing A Gap

The feed remembers a week at least, so the reader catches up by itself after a shorter outage. For a
longer one, and for the time between a dump and the first live update, Wikivoyage's own lists say what
changed. They go back 30 days. For more, load a newer dump first: [Search data](search-data.md#commands).

```bash
POD="kubectl -n travelamulet exec deploy/pipeline-relay --"
$POD ./pipeline catch-up --from 2026-12-01T00:00:00Z            # counts. --list names each page
$POD ./pipeline catch-up --from 2026-12-01T00:00:00Z --apply    # fetches them, about one a second
$POD ./pipeline catch-up --from 2026-12-01T00:00:00Z            # again: what is still missing?
```

1. **Choose `--from`** some hours before the gap. For a dump that is the date in its name. Too early
   costs nothing: a page that is here at the listed revision or a newer one is left out.
2. **It reads three lists:** edits and new pages of articles, moves, and deletions with restores.
   Many edits of one page become one request.
3. **It hands each page to `pipeline filter`** through `wikivoyage.page-changes`, like an edit. So the page
   is fetched at its current revision, split again, and only passages that changed go through the model.
   New, moved, deleted, and restored pages take the same way as in [the live updates](#from-an-edit-to-a-request).
4. **Live edits go on meanwhile.** Only 20 pages are handed over at a time, so an edit waits at most
   about half a minute behind them.
5. **When it breaks off,** run it again. It leaves out what is done.

**Done once,** on 24 December 2026, for the time between the dump of 1 December and the first live update
on 23 December:

| | |
| --- | --- |
| Changed on Wikivoyage | 18,914 edits of 5,909 pages, and 395 moves, deletions, and restores |
| Fetched | 5,710 pages and the 395 events, in 1 h 58 min. The other 199 pages were here already |
| Passages that changed | 13,009 in 2,165 pages. The other pages had changed in ways that search does not read, or are redirects |
| Places | 32,697 before and 32,819 after |
| Complete? | Asked again afterwards: all 5,922 pages changed since 1 December are here. 20 of them drawn at random had Wikivoyage's current revision. No dead letters |
| Live edits meanwhile | Searchable after 10 to 15 seconds instead of 7. One that a deploy delayed took 3 min 21 s |

**All 258 moves arrived,** among them 235 districts that lost their city's name, such as
"Barcelona/Gràcia", now "Gràcia". Their page addresses here stay as they were. The deletions on the list
were redirects that made room for such moves, and pages we never had. No place was lost to them.

- **Redirects and disambiguation pages stay "new to us"** in the count, until their text was fetched
  once. They never become places.
- **These changes are not in the list of recent changes** that visitors see, and not in the metrics of
  delay: they are not new, and three weeks are no delay of the pipeline. The list says from when on it is
  complete ([`complete_since`](public-api.md#recently-changed)).
- **A dump never overwrites** a page that has a later revision. It does bring back a page that was
  deleted after the dump was made. A catch-up from the dump's date removes it again.

| To | Do |
| --- | --- |
| Stop reading Wikimedia | Set `replicas: 0` for `pipeline-reader` in `deploy/base/pipeline.yaml` and merge. It continues where it was, for at least a week |
| Stop asking Wikivoyage | The same for `pipeline-filter`. The changes wait in Kafka for a day |
| Stop sending requests | The same for `pipeline-relay`. The outbox grows |
| Stop the workers | `kubectl -n travelamulet annotate scaledobject embedding-worker autoscaling.keda.sh/paused-replicas=0`. To go on, the same with `autoscaling.keda.sh/paused-replicas-` |

## Telemetry

One trace follows an edit from the feed until search finds it: `read edit`, `select edit`,
`fetch article`, `send outbox message`, `make searchable`. It travels in the message's `traceparent`
header and, through the outbox, in a column. A trace begins only for articles of Wikivoyage; four
million a day would say nothing.

| Metric | What | Labels |
| --- | --- | --- |
| `travelamulet.feed.events` | Events read | `outcome`: `published`, `canary`, `invalid` |
| `travelamulet.feed.lag` | Age of the newest event | |
| `travelamulet.feed.missed` | Holes in the feed's offsets. Should stay 0 | |
| `travelamulet.feed.reconnects` | Connections that ended | `reason`: `closed`, `silent`, `refused` |
| `travelamulet.pipeline.lag` | Messages that a consumer has not handled | `group`, `topic` |
| `travelamulet.pipeline.page_changes` | Changed articles handled | `outcome`: `stored`, `repeated`, `gone`, `unknown_page` |
| `travelamulet.pipeline.failures` | Failed attempts, fetches included | `stage`, `reason` |
| `travelamulet.pipeline.dead_letters` | Messages set aside | `stage` |
| `travelamulet.outbox.waiting`, `travelamulet.outbox.oldest_age`, `travelamulet.outbox.sent` | The outbox | |
| `travelamulet.worker.requests`, `travelamulet.worker.duration` | Requests handled | `reason`, `outcome` |
| `travelamulet.worker.texts_embedded` | Passages the model read | |
| **`travelamulet.edit.searchable.duration`** | **From the edit until search finds it** | |
| `travelamulet.edit.stage.duration` | Its parts | `stage`: `read`, `store`, `embed` |

- **The relay measures lag and delays for everyone.** A worker that KEDA has stopped cannot say how
  much waits for it.
- **The lag of `dead-letter-replay`** is the number of dead letters that nobody has replayed.
- **Titles and page ids** are in logs and spans, and never in labels.

### Alerts And The Dashboard

They live with the monitoring stack. [Reliability](reliability.md) says what each is for, and
[the runbooks](runbooks/_index.md) what to do. `travelamulet_feed_missed_total` and other counters that rarely
move have no series until their first event, and `increase()` does not see that one: compare with the value
before, and count a new series in full.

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
