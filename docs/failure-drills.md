---
title: "Failure drills"
description: "What broke on purpose, what visitors noticed, and what was changed"
order: 15
---

# Failure Drills

On 24 December 2026 each important part of the live cluster was taken away, one after the other, while a script used the site
like a visitor. All times are UTC. Earlier and smaller tests are in [Live updates](live-updates.md#failure-tests),
and three Kafka brokers in [Kafka failover test](kafka-failover-test.md).

**In short:** nothing was lost in any drill. A single process that dies is back in seconds. The laptop was the
weak point: without it there was no website. Now the site moves to the other machine and is back in about a minute and a
half, with slower answers.

| Drill | What visitors noticed | For how long | Lost | First alert | Changed as a result |
| --- | --- | --- | --- | --- | --- |
| [1. AI service killed](#1-the-ai-service-dies) | Questions fail, places lack climate and advisory | 9 s | - | None needed | |
| 1. AI service in a crash loop for 5 min | The same | 6 min 20 s | - | 76 s | Runbook |
| 1. A version that cannot start | Nothing | - | - | 1 min 57 s | Runbook: the 5-minute limit did not work |
| [2. PostgreSQL deleted by force](#2-postgresql-dies) | 5 failed requests | 2 s | 0 | None needed | [#65](https://github.com/YashedP/TravelAmulet/pull/65): connecting gives up after 5 s |
| 2. PostgreSQL killed with `kill -9` | 5 failed requests | 2 s | 0 | 24 s | Runbook |
| [3. Kafka away for 16 min](#3-kafka-is-away) | Nothing. New edits late | - | 0 | 5 min 25 s | A flaky test |
| [4. Wikimedia away for 20 min](#4-wikimedia-is-unreachable) | Nothing. New edits late | - | 0 | About 13 min | Runbook |
| [5. Laptop drained](#5-the-laptop-goes-away) | No website | 10 min 48 s, **8 s after the change** | 0 | 3 min 46 s | The website may run on `amulet` |
| 5. Laptop lost for 10 min | No website, no answers for 5 min | 9 min 30 s, **38 s after the change** | 0 | 4 min 53 s | It and the AI service move after 30 s |
| [6. Tunnel killed](#6-the-way-in) | Cloudflare's error page | 2 s | - | None needed | |
| 6. Traefik killed | Nothing | - | - | None needed | |
| [7. Data disk full](#7-the-data-disk-fills) | Not done, only read | | | **None would have come** | [#69](https://github.com/YashedP/TravelAmulet/pull/69): it is measured now, and the alert reads it |

## How It Was Done

- **A probe asked the public addresses** from a Mac at home, through Cloudflare and the tunnel, like a visitor: two pages
  or API reads a second, and a question every 25 to 75 seconds, which stays under the
  [limit on questions](public-api.md#limits). A place's page also asks the AI service for the climate, so once a second
  the probe saw whether that one answered.
- **The alerts were silenced and still fired.** Their times are from Alertmanager. Prometheus looks every 15 to 30 seconds.
- **The pipeline was counted** before and after: outbox, changes, texts, vectors, the place in the feed, and what waits in
  Kafka. Wikivoyage's own list of edits, through [`pipeline catch-up`](live-updates.md#closing-a-gap), is the
  independent check.
- **One drill at a time,** each from a healthy state. Other sites on the laptop were asked every 30 seconds.
- **From 17:04:14 to 17:04:52 the Mac itself had no network.** The monitoring machine saw every page up in that
  time. Those requests are left out.

## 1. The AI Service Dies

**Killed once.** 16:59:38: `kubectl delete pod --grace-period=0 --force`.

| | |
| --- | --- |
| A new pod is ready | After 9 s |
| Questions in that time | 2 of 2 got `503 search_unavailable`. The website says "The answer could not be loaded" and offers to try again |
| Place pages in that time | 9 of 9 opened, without climate and advisory |
| Everything else | Unchanged |
| Alert | None, and none was needed |

**A crash loop.** From 17:01:55 to 17:06:55 its process was ended each time it had started.

| | |
| --- | --- |
| Without the service | 6 min 20 s: the 5 of the drill, and 80 s more |
| Questions | 5 of 5 got `503 search_unavailable` |
| Place pages | All opened, without climate and advisory |
| Alerts | `CrashLoop` after 76 s. `ErrorBudgetBurn` for the answers after 2 min 6 s |
| Runbook | Right, but it did not say why the service stays away after the cause is gone |

**This is the designed behaviour.** Search itself runs in the AI service, so there is no "search only" without it. The API
does not pretend, answers within 0.4 seconds, and keeps everything else.

**The 80 seconds** are Kubernetes' pause between starts, which doubles up to five minutes. Deleting the pod
ends the pause at once. The [runbook](runbooks/crash-loop.md) says so now.

**A version that cannot start,** merged like any other ([#66](https://github.com/YashedP/TravelAmulet/pull/66)). The new pod
came at 17:31:44 and crashed at once, again and again.

| | |
| --- | --- |
| What visitors noticed | Nothing. The new version gets no request before it is ready, not even the first tenth |
| Alert | `CrashLoop` after 1 min 57 s |
| Taken back after 5 minutes, as [Releases](releases.md) promised? | **No.** After 11 minutes it was still trying |

**Why:** Argo Rollouts does not count the five minutes while an older version of the service has a date on which it is to be
stopped. After a release that was taken back, that date is never removed. One from the morning was still there. When the
date was deleted by hand, the release was taken back 6 seconds later. The last step of
[the runbook](runbooks/release-stopped.md) removes it now. Nobody is at risk meanwhile: the release only hangs.

## 2. PostgreSQL Dies

In the two real drills, 500 pages were on their way through the workers.

| | Planned restart | Pod deleted by force | `kill -9` of the server |
| --- | --- | --- | --- |
| At | 16:49:45, for [a new setting](platform.md#limits-in-the-database) | 17:57:17 | 17:59:43 |
| Accepts connections again after | 4 s | 2 s | 2 s |
| Failed requests of visitors | 7 | 5 | 5 |
| What they saw | "Too busy" (503) or an error (500) | The same. Two waited 6 s for it | The same |
| Crash recovery | - | Not needed | 0.2 s. 4 MB of log were read again |
| Lost or done twice | 0 | 0 | 0 |
| Processes that had to be restarted | 0 | 0 | 0 |
| Alert | None, as designed | None, as designed | `DatabaseRestarted` after 24 s |

- **"By force" is not a crash.** Kubernetes still gives the server up to two seconds, and PostgreSQL needs less than one for
  a clean stop. Only the `kill -9`, from the node, was a real one.
- **What was lost:** nothing. Afterwards no request waited and none was set aside, no message was left in the outbox, no change
  was there twice, and every passage had its vector.
- **The vector index is slow for a few searches.** The first full question, 36 seconds after the crash, took 2.6 seconds, and
  the next three 1.8, 1.7, and 1.4. All were under the target of 3.

**What it found: the feed's reader stood still for 2 min 17 s after a restart of 4 seconds.** Its attempt to connect began
while the database had no address. Linux repeats the first packet of such an attempt for over two minutes, to an address that
is gone, and the Go programs had set no limit. [#65](https://github.com/YashedP/TravelAmulet/pull/65) gives up after 5
seconds and tries again. In the two drills after it, every process was back within 8 seconds.

## 3. Kafka Is Away

Switched off through Git ([#67](https://github.com/YashedP/TravelAmulet/pull/67)) from 18:03:45 to 18:19:52. Ten minutes
were planned. It became 16, because a flaky test held up the pull request that brought it back. The test is repaired.

| | |
| --- | --- |
| What visitors noticed | Nothing: no failed request of 2,555 before, during, and after. The newest edits were missing |
| How far the reader fell behind | 16 minutes, about 36,000 events of all wikis |
| Caught up | 30 seconds after Kafka was ready |
| Holes in the feed's own numbering | 0 |
| Wikivoyage's list for these minutes | 3 edits. All 3 are here, once each, and were searchable 33 seconds after Kafka was ready |
| Alerts | `KafkaDown` after 5 min 25 s. `ErrorBudgetBurn` for the pipeline after 13 min 17 s |
| Runbook | Right. It knew only outages of seconds |

**Why nothing is lost:** the reader saves its place only after Kafka has confirmed everything before it. So its place
stood at 18:03:40 the whole time, and it asked Wikimedia for everything since then. Wikimedia keeps at least a week, so that,
and not the disk here, is how long Kafka may be away.

## 4. Wikimedia Is Unreachable

The feed's reader was cut off for 20 minutes, from 18:25:39 to 18:45:58, and the part that fetches articles for 26, from
18:22:38 to 18:48:58. Fifteen were planned, but the alert needs 20.

**How:** a NetworkPolicy that lets both reach the cluster only. It was made by hand and deleted afterwards, because a change
through Git takes seven minutes to arrive, and the times had to be exact. Such a policy leaves open connections alone, so the
reader's was closed on the node as well.

| | |
| --- | --- |
| What visitors noticed | Nothing: no failed request of 3,400. The newest edits were missing |
| How the reader tried again | After 1, 2, 4, 8, 16, 32, and 64 seconds, then every 2 minutes |
| Connected again | 1 min 48 s after the way was open: it was waiting for its next attempt |
| Caught up | About 40 seconds later, with 85,000 events |
| Holes in the feed's own numbering | 0 |
| Wikivoyage's list for these minutes | 3 edits. All 3 are here, once each |
| The fetcher, with edits waiting and no way out | Tried the same page again and again, up to a minute apart. Nothing was set aside |
| All searchable | 57 s after the last way was open |
| Alerts | `FeedSilent` after 20 min 10 s. `ErrorBudgetBurn` for the pipeline after 5 min 17 s, because its hour still held the bad minutes of drill 3. Alone it takes about 13, as there |
| Runbook | Right about the cause. It said "for 15 minutes", but 5 more pass before those 15 begin |

## 5. The Laptop Goes Away

The website, the AI service, the workers, and everything that deploys run on a laptop on Wi-Fi. The laptop itself was never
touched: other sites run on it, and all of them stayed up.

| | Planned: `kubectl drain`, 18:51:26 | Lost: agent stopped, 19:05:14 | **Lost again, after the change, 19:34:14** |
| --- | --- | --- | --- |
| Counts as lost after | At once | 49 s | 50 s |
| Website away | 10 min 48 s, until the laptop was back | 9 min 30 s, until the laptop was back | **38 s** |
| Questions fail for | 21 s | 5 min 4 s | **35 s** |
| Place pages lack climate and advisory | 21 s | 5 min 4 s | **35 s** |
| Places, changes, sign-in in the API | Always worked | Always worked | Always worked |
| Where the AI service went | `amulet`, 15 s of it for the image | `amulet` | `amulet` |

**What a visitor saw before the change:** the website's address said only "no available server". The API was fine,
and the AI service had long moved, but there was no page to ask from.

### What Was Changed

The AI service was always allowed on `amulet`. The website was not, although it needs 80 MB. And Kubernetes waits five minutes
before it gives up a pod on a lost node. Now:

- The website prefers the laptop and may run on `amulet` ([Frontend #10](https://github.com/YashedP/TravelAmulet-Frontend/pull/10)).
- Both move after 30 seconds instead of five minutes ([#71](https://github.com/YashedP/TravelAmulet/pull/71)). With the time
  until a node counts as lost, that is about a minute and a half. A short pause of the Wi-Fi moves nothing.

**What it costs:** about 650 MB on `amulet`, only while the laptop is away. PostgreSQL, Kafka, and
everything else there still had 1.2 GB left.

### What The Site Is Like Without The Laptop

- **Answers are slower:** half came within 3.3 seconds, and the slowest took 4.3. On the laptop it is 1.4 and
  2.5. `amulet` has 2 processor cores for everything, and re-ranking alone wants more. So about two thirds miss the
  [target of 3 seconds](reliability.md#the-targets). 2 of 29 failed: one passed the limit of 5 seconds for a search, and one
  broke off after 20 milliseconds for a reason that was not found.
- **Edits wait.** The workers may not run on `amulet`: two of them do not fit beside the database. Kafka keeps the requests
  for a week.
- **The Wi-Fi is no longer needed.** On an ordinary afternoon it is: 7 of some 5,000 place pages came without their climate, because
  the laptop did not answer for a second or two. The Wi-Fi is the likely reason.
- **Nothing can be deployed.** Argo CD, Argo Rollouts, KEDA, and the controller for secrets wait for the laptop.
  What runs is not affected.
- **`amulet` alone is still a single machine.** The change removes the laptop from what a visitor needs. It does
  not add a second database.

**Nothing moves back by itself.** When the laptop returns, the AI service and the website stay on `amulet` until their pods
are replaced. [The runbook](runbooks/node-not-ready.md#afterwards) has the command. It costs a few seconds.

### What This Did Not Show

Stopping the agent stops only the part that reports to Kubernetes. **The containers on the laptop kept running,** and so did
its network. So the drill proves what the control plane does: when it counts the node as lost, how requests stop going
there, and that everything moves. It does not prove what happens to a request that is on its way when the laptop loses its
power or its Wi-Fi. For the first 50 seconds after a real loss, requests still go there and hang, while in the drill they
were answered. So a visitor would be without the site for about a minute and a half, and not 38 seconds.

A planned drain was repeated as well: the website was away for 8 seconds instead of almost 11 minutes, with its image already on
`amulet`.

### The Alerts

| | Planned | Lost | After the change |
| --- | --- | --- | --- |
| `PageDown` for the website | After 3 min 46 s | After 4 min 53 s | Not needed |
| `NodeNotReady` | Never: a drained node is ready | After 6 min 23 s | After 6 min 21 s |
| `WorkloadDown` | After 10 minutes, one for each of nine parts | The laptop was back first | The laptop was back first |

The runbook was wrong in the sentence that mattered most: "Kubernetes moves nothing". It is rewritten.

### Coming Back

The laptop was ready again 4 to 7 seconds after its agent started, and everything on it ran within half a minute. **Once it did
not:** after the last drain, Argo CD could not start for 4 minutes. Its first step copies a program of 265 MB, and what is not
yet on the disk counts as its memory. While all pods started at once, that passed its limit of 100 MiB five times. No visitor
notices, but without that pod nothing can be deployed, not even a repair. The limit is 400 MiB now
([#72](https://github.com/YashedP/TravelAmulet/pull/72)). Of the alerts, only the laptop's own one for memory spoke in these
minutes. `WorkloadDown` would have come after ten.

## 6. The Way In

Two single parts that every request passes. Both were ended by force.

| | Tunnel (`cloudflared`), 17:26:20 | Traefik, 17:28:17 |
| --- | --- | --- |
| Ready again after | 3 s | 4 s |
| Visitors turned away | 4 requests in 2 s, with Cloudflare's error 502 or 1033 | None. Two requests waited 1.3 s |
| Came back by itself | Yes: four new connections to Cloudflare within 4 s | Yes |
| Alert | None. `TunnelDown` waits 5 minutes | None |

Traefik's absence was hidden by the tunnel, which tries a connection again after a second.

## 7. The Data Disk Fills

**Not done,** only read from the settings. `amulet` has two disks: 20 GB for the system, and 59 GB for PostgreSQL, Kafka,
the images, and the control plane, with 47 GB free.

| What can grow | What stops it |
| --- | --- |
| Kafka | Size limits of its topics: 3.7 GB together |
| PostgreSQL's log of changes (WAL) | About 1 GB (`max_wal_size`). Nothing holds it back for longer: no replica, no archive |
| PostgreSQL's temporary files | 1 GB for each process of the services |
| PostgreSQL's tables | Nothing. Each index version is about 0.8 GB |
| Images | Kubernetes deletes unused ones when the disk is 85% full |
| The telemetry agent's queue | 2,000 parcels, on the system disk |

So it would take a new kind of data, not a runaway. When the disk is full, PostgreSQL stops at the first change
it cannot write, and with it every page. Kafka ends itself too. What is already stored should survive
that, and it was not tried.

**What reading found: nobody would have been told.** The alert `DiskLow` looked at the system disk only. Its second
sign, Kubernetes' own "disk pressure", can never appear on `amulet`, because the node's settings only name memory. Since
[#69](https://github.com/YashedP/TravelAmulet/pull/69) the cluster reports the data disk as well, and
since the same day `DiskLow` reads that number. The rule passes its test in the monitoring stack's repository. It has not been
seen to fire on a disk that is really full.

## What Remains Unproven

- **A real loss of power,** of the laptop or of the host. Killed processes leave the system's file cache alone.
- **A broken disk.** There is one copy of the database and no backup.
- **The home's internet connection.** Without it nobody reaches the site, and no alert reaches the owner.
- **The loss of `amulet` or its host.** Everything is gone then, and nothing takes over.
- **A broker's failover in production.** There is one broker. It was tested with [three on a laptop](kafka-failover-test.md).
- **A full disk.**
- **A Wi-Fi that comes and goes** every few minutes. The site would move once and then stay on `amulet`.
- **Two failures at once,** and any failure under load. The probe is a handful of visitors.
- **An answer that is being written** when something dies. The site runs without a model.

## Five Honest Sentences For An Interview

1. I took away the main parts of a live two-node cluster, one at a time, and no edit and no message was lost, which I checked
   against Wikivoyage's own list and not only against my own counters.
2. The most useful drill was the boring one: a planned database restart of four seconds stopped the feed for over two
   minutes, because one client had no limit for connecting.
3. The site depended on a laptop on Wi-Fi, and letting the website run on the other node cut an outage of as long as the laptop was
   away to about a minute and a half, at the price of answers that take three seconds instead of one and a half.
4. Two safeguards I had written down did not work: the five-minute limit for a release that cannot start, and the alert for a full
   disk, which watched the wrong disk.
5. It is still one machine with one database and no backup, so this shows that it recovers from failures, and not that it is highly
   available.
