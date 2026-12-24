---
title: "Load test"
description: "How much this setup serves, and what gives out first"
order: 12
---

# Load Test

First done on 23 December 2026, and again on the 24th after two fixes, on the live cluster, without a language
model.

> **This setup serves 150 questions a minute within the target, the most that was tried.** Above about 50 a
> minute some answers come without re-ranking, which the laptop's processor limits.

> **It serves 80 page reads a second.** Before the fix it was 40, and at 80 the database ran out of
> connections.

> **No answer waits for the weather source any more.** Before, one question alone could miss the target.

> **What misses the target now is other work.** While the workers embedded thousands of changed pages, almost
> half of the answers [took over 3 seconds](#while-the-workers-are-busy).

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
| **After the fixes** | | | | |
| 30 | 1.3 s | 2.1 s | 0 of 38 | |
| 60 | 1.7 s | 2.8 s | 0 of 76 | |
| 120 | 0.7 s | 2.9 s | 0 of 150 | |
| 150 | 0.5 s | 2.9 s | 0 of 188 | |

**The fixes were not about this table,** and it is not faster: the questions were asked once before, so their
climates were stored on both days. At 150 the difference between 3.2 and 2.9 seconds is within the noise of one
run. During the second run [the control plane](platform.md#the-control-planes-memory) also used up to a core of the
database's machine.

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
their speed yet; the test stops at one second. **Before** is 23 December, **after** is the 24th, when climates and
advisories no longer opened connections of their own.

| Requests a second | Half within, before and after | 95% within, before and after | Failed, before and after |
| --- | --- | --- | --- |
| 20 | 90 ms, 28 ms | 183 ms, 54 ms | 0 of 1,200, 0 of 1,500 |
| 40 | 92 ms, 33 ms | 217 ms, 116 ms | 0 of 2,401, 0 of 3,001 |
| **80** | 170 ms, 29 ms | **1,356 ms, 90 ms** | **19 of 3,346, 0 of 6,000** |

**The database's connections were the first limit.** All 19 failures were real 500s, and all said
the same: `too many clients already` or `remaining connection slots are reserved` (`SQLSTATE 53300`).
A place page asks the AI service for the climate and the advisory, and each of these opened a new connection
that nothing limited. Opening one also takes time, which is why everything got faster.

**Now every process has a share** ([Connections](platform.md#connections)). At 80 a second the API used 4 of its
7 connections and never waited for one. All together held at most 15 of 47. Should a pool run empty all the
same, the answer is a 503 with `Retry-After`.

**The new limit was not found.** At 120 a second a deploy replaced the API in the middle, and the test's port-forward
broke, so that step is left out. It was not repeated, because of [what the broken
port-forward did](#what-the-test-broke). At 80 the shared host was 59% busy, and 86% before.

## A Question About A New Place

On 23 December, 1 of 8 questions took 7.3 seconds with nothing else going on, because its places had no stored
climate and waited 3 seconds for Open-Meteo.

**Now nobody waits for it.** Eight questions that nobody had asked (`run.sh new 1`), through the API: 1.6 seconds for
half, and 2.2 for the slowest. A place without a climate is told so within 0.14 seconds and goes on the
[list](tools.md#nobody-waits-for-it). Of the first 26, 14 were read within 40 minutes of the busy evening, each in 1.2 seconds at
the median and 5.9 at most.

## While The Workers Are Busy

Not planned: on 24 December someone fetched 5,700 changed pages, and the workers embedded them for two
hours. In that time a script asked one question a minute through the public address. **Of 71 questions, 33 took over 3
seconds, and 7 of them ended without places.** Ten minutes after the workers were done, eight of eight took under 1.3
seconds. The word and the vector search took 1 to 3 seconds instead of 0.3. Three things came together, and
their shares were not measured one by one:

- The workers wrote into the same indexes and used the same laptop.
- For about 25 of the 68 minutes [the control plane](platform.md#the-control-planes-memory) kept the database's machine busy.
- Three [releases](releases.md) sent their checks, a question every 3 or 4 seconds.

One mistake was found and fixed: the workers had twice the AI service's claim on a busy processor
(`resources.requests.cpu`). Now it is the other way round, ten to one.

## What To Change First

1. **Slow the workers down while visitors ask,** or fetch large batches at night. Work in the background is what a
   single visitor feels now.
2. **A second copy of the AI service** only helps on another machine. On this laptop two copies would share
   the same processor.

## What The Test Broke

At 120 reads a second a deploy replaced the pod behind the port-forward. `kubectl` reported 400 broken
streams, and the k3s server probably kept what belonged to them. Together with something else it then spent
[1.7 cores on collecting garbage](platform.md#the-control-planes-memory) for 46 minutes. So:

- **Nobody may deploy during a test.** Look at the open pull requests and running workflows first.
- **Do not send more than 80 reads a second through a port-forward.** A test pod inside the cluster is the better way.

## How It Was Done

```bash
brew install k6 jq
export KUBECONFIG=~/.kube/travelamulet.yaml PROMETHEUS=http://...   # the monitoring stack's
loadtest/run.sh reads 5 10 20 40 80
loadtest/run.sh warm 1
loadtest/run.sh asks 10 20 30 40 60 80 100 120 150
ORIGIN=https://travelamulet.yashjani.com loadtest/run.sh visit 1    # eight questions through the API
ORIGIN=https://travelamulet.yashjani.com loadtest/run.sh new 1      # eight that nobody asked, ten minutes later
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
of a question is not in the table. Eight questions through the API took 1.6 seconds for half of them on the
23rd, and two took over 3. On the 24th it was 1.1 seconds, and 1.3 for the slowest. No setting of the live site was changed.

## What It Does Not Show

- **Written answers.** A model adds seconds and costs money. The target speaks of the places, which come first.
- **Many different questions.** Twelve were repeated, so the database had their pages in memory.
- **A long load.** A laptop gets warm and slows down. No step was longer than 80 seconds.
- **An exact number.** Each step ran once. Someone else's 100 searches ran during the first minute of the
  second series, and a deploy ruined the first try at 80, which is left out.
