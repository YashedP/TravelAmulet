---
title: "Kafka failover test"
description: "What the pipeline does when brokers of a temporary three-broker Kafka fail"
order: 7
---

# Kafka Failover Test

[The cluster runs one Kafka broker](live-updates.md#kafka), so it has no failover. This page is about a
**test on a laptop**, on 24 December 2026: three temporary brokers, the project's real pipeline, and brokers that
were killed, cut off, and restarted under load.

**In short:** nothing was lost, and nothing came out of order, in 24 runs with 87,600 events. Losing one broker
stopped sending for about 10 seconds, and for up to 20 when it vanished from the network. The test and its
preparation found three things [to fix or to know](#what-it-found).

## Setup

| Part | What ran |
| --- | --- |
| Kafka | Three brokers, Apache Kafka 4.3.2 in KRaft mode. Each is a controller too. The settings of `deploy/platform/kafka`, with `default.replication.factor=3`, `min.insync.replicas=2`, and `unclean.leader.election.enable=false`, also for Kafka's own topics |
| PostgreSQL | Temporary, with the repository's migrations, 247 real Wikivoyage articles, and their 2,016 passages and vectors |
| Pipeline | The real `pipeline filter`, `pipeline relay`, and one real worker. The real reader's code, on a made-up feed in Wikimedia's form |
| Load | 40 events a second, as in the real feed. Every fourth is an edit of one of the articles; in the real feed that is one in thousands |

All of it ran in containers with their data in memory, and used about 1.2 GB. Nothing asked Wikimedia.

**How it was counted.** Each event has a number. After each run the audit compared, one by one, the numbers that the
feed sent with those in the three topics, in `article_changes`, and in the outbox. It also compared all passages and
vectors with those before. To check the audit itself, it was given an event that was never sent, and it reported one lost.

**"Killed"** means `kill -9` of the Kafka process. Its files and the system's file cache stay, as when a
process dies on a real machine.

## The Settings The Code Uses

| | Go (reader, filter, relay) | Python (worker) | Right for three brokers? |
| --- | --- | --- | --- |
| Acknowledgement | `acks=all`, by default until now | `acks=all`, through idempotence | Yes. Both are written down now |
| Idempotent producer | On | On | Yes |
| Retries | Without an end | Without an end, for 5 minutes a message | Yes. The worker sends a dead letter again after that |
| Time for an answer | 10 s for Kafka, and 10 s more for the network | 30 s for a send, 60 s for other requests | Works. [Shorter is better](#for-the-day-there-are-three-brokers) |
| Place in the topic | Saved after the work, never automatically | The same | Yes |
| A group without a place begins | At the oldest message | The same | Yes: it repeats work and skips none |
| Copies of a new topic | **1, in the code** | - | **No.** Now the broker decides |

## Results

Each failure was done three times. Where runs differ, the table has the lowest, middle, and highest value.

| What was done | Events | Lost | Out of order | Sent twice | Longest pause in sending, s | Edits were late until, s after the failure | Slowest edit, s |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Nothing | 7,200 | 0 | 0 | 0 | 0.1 / 0.1 / 0.2 | - | 2.1 / 2.4 / 3.8 |
| **(a) Leader of a busy partition killed,** started again after 25 s | 9,000 | 0 | 0 | 0 | 8.3 / 9.2 / 9.3 | 12 / 16 / 29 | 11 / 15 / 28 |
| **(b) Two of three killed,** one started after 30 s | 12,000 | 0 | 0 | 0 | 33 / 39 / 43 | 74 / 75 / 76 | 71 / 72 / 72 |
| **(b) The same for 90 s** | 18,000 | 0 | 0 | 5 / 6 / 6 requests | 92 / 92 / 106 | 139 / 144 / 174 | 135 / 140 / 167 |
| **(c) Leader of the controllers killed,** which is a broker too | 9,000 | 0 | 0 | 0 | 10.7 / 11.0 / 11.2 | 18 / 18 / 21 | 17 / 17 / 19 |
| **(d) A broker cut off from everything** for 30 s | 9,600 | 0 | 0 | 0 | 10.5 / 20 / 20 | 35 / 50 / 54 | 34 / 48 / 52 |
| **(d) A broker cut off from the other brokers only** for 30 s | 9,600 | 0 | 0 | 0 | 8.3 / 8.9 / 9.2 | 39 / 40 / 42 | 36 / 38 / 38 |
| **(e) All three restarted,** one after the other, in 26 to 36 s | 13,200 | 0 | 0 | 0 | 0.3 / 0.4 / 0.6 | 0 / 0 / 13 | 2.1 / 2.6 / 5.6 |

- **Sending** is the reader's sending to `wiki.edits`. **Late** is an edit that was searchable more than 5 seconds after it was made.
- **The places, passages, and vectors** were the same after every run, and no message became a dead letter.
- **The worker did a few requests twice** in (b), beyond those sent twice: it had finished them and could not save its place.

### What Happens In Each

- **(a), (c)** Kafka gives a silent broker 9 seconds, and then the others lead its partitions. That is nearly all of the
  pause. A planned stop, as in (e), hands over first, so there is almost none.
- **(b) With two brokers gone, no event was acknowledged,** and none was lost. The reader stopped reading its feed, and the
  outbox kept the requests. Sending went on 2 to 16 seconds after one broker was back. Two reasons hold the writes back
  here: one copy is fewer than `min.insync.replicas`, and one controller of three is no majority. Without one the
  remaining broker cannot even note that the others are gone, and the client's log has no `NOT_ENOUGH_REPLICAS`, only sends
  that did not succeed. The next section shows the refusal alone.
- **(d)** A dead process refuses a connection at once. A vanished one says nothing, and the clients wait for their own time limits:
  the 20 seconds match those of the Go client.
- **After the failure** consumers take longer than producers: a group has to find its new coordinator and share its partitions again.

### What The Application Logged

| | |
| --- | --- |
| Filter | `read from Kafka failed: unable to join group session … connection refused` in (b), and sometimes `place in Kafka not saved` |
| Relay | **Nothing while a batch waits for Kafka.** After 60 s `outbox not sent: … idle-in-transaction timeout`. Its measurements failed with `backlog not measured` |
| Reader | **Nothing.** The Go client's own messages, which only the test turned on, say `produce request failed, triggering metadata update` |
| Worker | `Connect to … failed: Connection refused`, and `Consumer group session timed out` |

So a stalled send shows in the metrics (`travelamulet.feed.lag`, `travelamulet.outbox.oldest_age`) and not in the logs.

## What The Settings Are Worth

The same brokers with other settings, and with messages of the test's own, sent one by one. Three runs each.

**A leader is cut off from the other brokers, and its clients still reach it.** It does not know that another broker leads now.

| | Acknowledged | Of these, lost |
| --- | --- | --- |
| `acks=all` | 709 / 1,151 / 1,250 | **0** |
| `acks=1` | 1,847 / 1,858 / 1,932 | **1,210 / 1,291 / 1,463** |

With `acks=1` the old leader said yes to everything. When it came back it dropped what the new leader did not have.

**The only copy that is up to date dies, and an older copy comes back.** A topic with two copies: 100 messages while one
copy is down, then the other is killed and the first returns. The third controller stays, so there is a majority.

| `min.insync.replicas` | `unclean.leader.election.enable` | The 100 messages with one copy left | With only the old copy back | Lost of what was acknowledged |
| --- | --- | --- | --- | --- |
| 1 | `false` | Acknowledged | No leader. Writes fail until the other is back | 0 |
| 1 | `true` | Acknowledged | The old copy leads | **100 of the 100** |
| 2 | `false` | Refused: `NOT_ENOUGH_REPLICAS` | No leader | 0 |
| 2 | `true` | Refused: `NOT_ENOUGH_REPLICAS` | The old copy leads, and refuses writes | 0 |

- **`unclean.leader.election.enable=false`** prefers no answer to a wrong one: the partition waits for the copy that has everything.
- **`min.insync.replicas=2`** acts earlier: nothing is acknowledged that only one broker has.
- All twelve runs of this table gave the same numbers.

## What It Found

1. **New topics had one copy, whatever the cluster.** The code asked for one. On three brokers each topic would have
   died with its broker. Now the broker's `default.replication.factor` decides.
2. **A dead letter that Kafka refused was lost.** The worker took an empty send queue for "delivered", and a refused message
   leaves the queue too. Now it reads the answer. This was found by reading the code; the test above had no dead letters.
3. **An outage of more than a minute sends some requests twice.** The relay keeps its transaction open while it waits for Kafka, and
   PostgreSQL ends one that is idle for 60 seconds. The sending then succeeds and cannot be marked. This is what
   [at least once](live-updates.md#what-is-promised) means, so it stays: at most one batch of 200, and doing it again changes nothing.

The first two are fixed in [#55](https://github.com/YashedP/TravelAmulet/pull/55). The tests above ran with the fixes.

## What It Does Not Show

- **Anything about the production cluster.** That has one broker, and [its own failure tests](live-updates.md#failure-tests).
  While its broker is down, nothing moves.
- **The loss of a machine, a disk, or power.** Three processes on one computer share its kernel, clock, and memory, and
  their data was in memory. A `kill -9` leaves the file cache alone.
- **Speed.** The computer was busy with other work, and the load was 40 events a second. The seconds would differ elsewhere.
- **Rare faults.** Three runs find what happens each time. They cannot prove that nothing is ever lost.
- **Slow or lossy networks,** a full disk, an upgrade between versions, or two failures one after the other.
- **The reader's real connection.** The feed was made up, and the process around the reader's code belongs to the test.

## For The Day There Are Three Brokers

| Setting | Value | Tested here |
| --- | --- | --- |
| Machines | Three, one broker on each. On one machine three brokers fail together | No |
| `default.replication.factor`, `offsets.topic.replication.factor`, and the other internal topics | 3 | Yes |
| `min.insync.replicas` | 2: one broker can be away, for example for an upgrade | Yes |
| `unclean.leader.election.enable` | `false`, Kafka's default, written down | Yes |
| `acks`, idempotence, saving the place after the work | As they are | Yes |
| `KAFKA_BROKERS` | All three | Yes |
| The topics that exist | Need a reassignment of their partitions to get more copies. `pipeline topics` does not do it | No |
| The Go client's time for an answer | Less than 10 s + 10 s, so that a vanished broker costs no more than a dead one | No |
| `flush.messages=1` | Can go. It is there because no second broker has a copy | No |

## What I Would Say In An Interview

1. Production runs one Kafka broker on a small home cluster, so it has no failover, and I say so.
2. To learn what my client settings are worth, I ran the real pipeline against three temporary brokers on my laptop, and
   killed, cut off, and restarted them while I counted every message.
3. Nothing acknowledged was lost in any run of the pipeline, sending paused for about 10 seconds when a leader died, and a few
   messages were sent twice after a long outage, which the database absorbs because every step can be repeated.
4. The same cut with `acks=1` lost more than a thousand acknowledged messages, which showed me that three copies are worth little
   when the producer does not wait for them.
5. It is a laptop test of settings and not proof of high availability: I have never run a replicated Kafka in production,
   and I have not tested the loss of a machine or a disk.

## Run It Again

[`experiments/kafka-failover`](../experiments/kafka-failover) has everything, and one command runs it all.
