---
title: "Load test"
description: "How much this setup serves, and what gives out first"
order: 12
---

# Load Test

Done on 23 December 2026, on the live cluster, without a language model.

> **This setup serves about 120 questions a minute before the target breaks, limited by re-ranking on
> the laptop's processor.** Above about 50 a minute some answers already come without re-ranking.

> **It serves about 40 page reads a second.** At 80 the database runs out of connections, and the shared
> host out of processor.

> **One question alone can miss the target.** When its places have no stored climate, the answer waits
> up to 3 seconds for Open-Meteo.

## Questions

The target: 95% show their places within 3 seconds. Each step ran for 75 or 80 seconds.

| Questions a minute | Half within | 95% within | Failed | AI service, cores |
| --- | --- | --- | --- | --- |
| 10 | 1.1 s | 1.2 s | 0 of 13 | 0.7 |
| 20 | 1.2 s | 1.4 s | 0 of 25 | 1.1 |
| 30 | 1.2 s | 1.7 s | 0 of 38 | 1.9 |
| 40 | 1.1 s | 1.5 s | 0 of 50 | 2.8 |
| 60 | 1.7 s | 2.3 s | 0 of 75 | 4.7 |
| 60, again after a deploy | 1.9 s | 2.9 s | 0 of 80 | 4.7 |
| 80 | 1.9 s | 2.7 s | 0 of 107 | 4.8 |
| 100 | 1.8 s | 2.8 s | 0 of 134 | 5.1 |
| 120 | 0.6 s | 2.8 s | 0 of 161 | 5.4 |
| **150** | 0.6 s | **3.2 s** | 15 of 200 | 5.7 |

**Why re-ranking is the limit:**

- **It stops growing.** Minute by minute, searches rose from 70 to 100 to 135, and re-ranked ones stayed
  at 42 to 52. One runs at a time, and each uses several of the laptop's eight threads for about a second.
- **It is where the time goes.** At 150 a minute a slow answer of 3.8 seconds spent 1.9 on re-ranking, and
  0.5 each on the word and the vector search.
- **The database is idle.** PostgreSQL used at most 0.24 cores, and 80 MB that could not be taken back.
- **Why the half gets faster:** a question that finds two others being re-ranked or waiting for it is answered without
  re-ranking, in 0.6 seconds. Its order is a little worse: a good place was in the top ten for 86% of the
  test questions and not 89% ([Search quality](search-quality.md)). That is why 120 a minute hold at all.

**The 15 that broke off** did so on the way: the AI service counted 13 fewer questions than were sent and
answered every one it counted with 200. The test's own port-forward is the likely reason. It was not proven.

## Reads

Half were place pages, a quarter the featured places, a quarter recent changes. There is no target for
their speed yet; the test stopped at one second.

| Requests a second | Half within | 95% within | Failed | The shared host's processor |
| --- | --- | --- | --- | --- |
| 5 | 35 ms | 171 ms | 0 of 301 | 27% |
| 10 | 77 ms | 180 ms | 0 of 601 | 31% |
| 20 | 90 ms | 183 ms | 0 of 1,200 | 37% |
| 40 | 92 ms | 217 ms | 0 of 2,401 | 63% |
| **80** | 170 ms | **1,356 ms** | **19 of 3,346** | 86%, stopped by the guard |

**The first limit is the number of database connections.** All 19 failures were real 500s, and all said
the same: `too many clients already` or `remaining connection slots are reserved` (`SQLSTATE 53300`).
PostgreSQL allows 50. The API holds at most 25 and the search 8, so they alone would fit. But a place page
also asks the AI service for the climate and the advisory, and each of these opens a new connection that
nothing limits.

**The next is the processor of the host,** which other systems share. PostgreSQL took 0.9 cores and the API
0.2 of the 1.7 in use on the VM. Part of the rest is the test itself, because a port-forward runs through
the control plane there.

**One copy of the API is not the limit.** It used a quarter of a core.

## A Question About A New Place

Before the steps, 1 of 8 questions took 7.3 seconds with nothing else going on, and through the API 2 of 8
took over 3. The trace shows one second of search, and then:

```text
+1116 ms  GET ai … /climate   3001 ms   the API gives up after 3 seconds
          the same request in the AI service: 8.3 to 8.9 s, waiting for Open-Meteo
```

The places wait for the climates. A climate is stored the first time, so the same question is fast
afterwards. The load test therefore asked its twelve questions once before it measured.

## What To Change First

Nothing was changed for this test. In this order it would pay off:

1. **Give the climate less time,** or send the places first and the climate after them. This is the only
   limit that a single visitor meets.
2. **Let the climate and advisory lookups share the AI service's connection pool.** Then too many requests
   wait and do not fail.
3. **A second copy of the AI service** only helps on another machine. On this laptop two copies would share
   the same processor.

## How It Was Done

```bash
brew install k6 jq
export KUBECONFIG=~/.kube/travelamulet.yaml PROMETHEUS=http://...   # the monitoring stack's
loadtest/run.sh reads 5 10 20 40 80 120
loadtest/run.sh warm 1
loadtest/run.sh asks 10 20 30 40 60 80 100 120 150
ORIGIN=https://travelamulet.yashjani.com loadtest/run.sh visit 1    # eight questions through the API
```

- **Silence the alerts first,** in the monitoring stack: everything of this project, and of the machines it
  shares. Its watchdog sends messages on its own and cannot be silenced there.
- **It stops itself** at the first step that misses its limit, and when the host is over 85% busy for 30
  seconds, the watchdog gets no answer, or any public page of the house is down.
- **Requests start at a steady rate,** also when earlier ones are not done. A fixed number of patient users
  would ask a slow server less, and flatter it.
- **From a Mac through a port-forward,** so neither Cloudflare nor the tunnel was tested.

**The limit on asking was not touched.** A visitor may ask ten questions in ten minutes. The test asked the AI
service itself, which the limit does not cover, with the same request that the API sends. So the API's share
of a question is not in the table: eight questions through the API took 1.6 seconds for half of them, against
1.3 from the AI service. No setting of the live site was changed.

## What It Does Not Show

- **Written answers.** A model adds seconds and costs money. The target speaks of the places, which come first.
- **Many different questions.** Twelve were repeated, so the database had their pages in memory.
- **A long load.** A laptop gets warm and slows down. No step was longer than 80 seconds.
- **An exact number.** Each step ran once. Someone else's 100 searches ran during the first minute of the
  second series, and a deploy ruined the first try at 80, which is left out.
