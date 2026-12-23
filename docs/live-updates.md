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

1. Every event carries an id. The feed continues after the id it gets as `Last-Event-ID`, and
   it remembers at least a week.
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
