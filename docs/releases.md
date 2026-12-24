---
title: "Releases"
description: "How a new version gets its visitors, and how a bad one loses them"
order: 13
---

# Releases

A new version of the API or the AI service first gets a tenth of the requests. It is judged by its own
numbers, gets half, is judged again, and then gets all. A bad one loses its requests at once, and
nobody has to do anything for that.

```text
merge to main -> CI -> images -> one commit on the branch "deployed" -> Argo CD applies it
                                                                             |
                                                      Argo Rollouts sees a new pod template
                                                                             v
   visitor -> Cloudflare -> tunnel --+
                                     v
   API ---- http://ai-split ---> Traefik --- 90% ---> old version
                                     |
                                     +------ 10% ---> new version <--- checks, a steady pace, to both
                                                          |
                                            its numbers, once a minute
                                                          v
                          Prometheus on another machine <--- asked every 20 seconds by Argo Rollouts
                                                                             |
                                             good: 50%, judged again, 100% --+-- bad: 0%, old version stays
```

| Step | Takes about |
| --- | --- |
| The new pod starts and is ready | 20 s |
| 10% of the requests, judged | 3.5 min |
| 50%, judged | 3.5 min |
| 100%. The old pod stays for another 30 s | |
| **Together** | **7 min.** [Measured](#the-proofs): 6 min 46 s and 7 min 24 s |

## How The Requests Are Shared

- **Traefik counts requests, not pods.** Each service has two Kubernetes Services, `ai` and `ai-canary`, and
  a `TraefikService` with a weight for each. Argo Rollouts writes the weights, and into each Service which
  version it leads to. With one pod of each version, Kubernetes alone could only share half and half.
- **The API reaches the AI service through Traefik too,** by the name `ai-split`. Otherwise a new AI service would
  get no share, because its only caller is inside the cluster. The rule for that name refuses requests with
  `CF-Connecting-IP`, which Cloudflare writes into everything from outside.
- **A visitor can meet both versions** within a minute. Nothing pins them to one.

## How A Version Is Judged

**The new version is compared with the old one, in the same minutes.** Both get the same questions in turn,
and each limit is about the difference. `deploy/base/releases.yaml` holds the rules. One bad look is
enough to end a release.

| Number | Bad, compared with the old version | From, for each |
| --- | --- | --- |
| AI: answers that ended in an error | over 5 points more | 20 answers |
| AI: answers without a text whose places took over 3 s | over 20 points more | 20 answers |
| AI: climates and advisories that failed | over 5 points more | 20 requests |
| API: replies from 500 to 599 | over 5 points more | 40 requests |
| API: pages that took over 1 s | over 20 points more | 40 pages |
| Both: checks that failed, seen by their sender | over 5%, and at least two, more | |

- **3 seconds** is the [target](reliability.md) for answers. Pages have no target yet, and 1 second is the limit
  of the [load test](load-test.md).
- **Why 5 points and not the target's 1%?** With 20 to 40 requests, one failure is already 3 to 5%. A limit
  of 1% would roll back for one unlucky request. A version that fails 5% uses a month's error budget in six
  days, and that is worth stopping. One that fails 2% gets through, and the
  [alerts](reliability.md#the-alerts) have to find it.
- **Why 20 points for slowness?** The laptop's speed varies, and with 20 answers each, two equal versions easily differ
  by 10 points. This finds a version that is clearly slower, and not one that is a little slower.
- **Why not fixed limits?** That was the first try, and it took back a good version: 3 of its 26 answers were
  over 3 seconds, while the embedding workers kept the laptop and the database busy. The old version
  was slower still in those minutes. With fixed limits, a busy system also could not get the release that helps it.

### When The Model Is Turned On

**The comparison must be of the same kind of answer.** A written answer sends its places after two calls of the model, and
search results without any. So the version that turns the model on is slower in every written answer, by design.
The rule once counted all answers: from the ninth written answer among 35 checks on, a good version would have
been taken back. A few friends who try the site are enough for that. Now it counts only answers without a text, which the
checks ask of both versions.

Tried on 24 December 2026 with the service's own code, a scripted model that takes 2.5 seconds for a call, and a real
Prometheus: 35 checks for each version, and 12 written answers in the new one.

| Rule | Share of slow answers, new less old | Verdict |
| --- | --- | --- |
| All answers | 26 points | Taken back |
| Answers without a text | 0 points | Good |

So **no release looks at how fast or how good written answers are.** The [launch run](../evals/README.md#the-launch-run)
measures that before a model or a prompt changes, and the alerts afterwards.

**Most of the requests are not visitors.** The site has a few an hour, and a tenth of nearly nothing proves
nothing. So a Job sends requests to both versions while the new one is judged: a question and two facts every 3
seconds, or a page every second, in turn to the one and the other. That is an honest test of what the checks ask for,
and no more. The questions ask for search results only, so they will not cost money when a model is connected.

| What happens | Then |
| --- | --- |
| Too few requests for a verdict in 8 of the 9 looks | The release stops where it is, neither promoted nor taken back. [Runbook](runbooks/release-stopped.md) |
| The new pod is not ready within 5 minutes | Taken back, unless an earlier release was [taken back and not cleaned up](runbooks/release-stopped.md#what-to-do). Then it is tried for ever, without visitors |
| Prometheus cannot be reached five times in a row | Taken back: a version that nobody can judge is not promoted |

## After A Bad Version

**The old version runs with all requests. Git still names the bad one.** The Rollout says `Degraded`, and so
does the Argo CD Application `travelamulet`, while its sync says `Synced`. After 10 minutes a quiet notice comes.

What a person does next:

1. Look at why: [the runbook](runbooks/release-stopped.md).
2. Revert the commit on `main`, or merge a fix. Either makes a new version, which is released and judged like any other.

**Nothing writes that revert by itself, on purpose.** The site is already safe, so there is no hurry. A robot would need
the right to write to this repository from inside the cluster. And it cannot tell a bad commit from a bad
minute of the laptop, for which the right answer is to try the same version again.

- The next merge that touches the same service tries again, with the bad change still in it, and is
  taken back again.
- **The other processes of the same commit stay new.** `pipeline-*` and `embedding-worker` run the same images and
  are replaced at once. So are changes of settings and network rules.

**Old ConfigMaps stay.** The old version's pods need theirs to start again, so Argo CD does not remove them
(`generatorOptions` in `deploy/base/kustomization.yaml`). They are small, and can be deleted by hand now and then.

A merge starts a release only of the service whose image it changes (`scripts/publish-deploy.sh`). A change of
the docs starts none.

## The Proofs

On 24 December 2026, on the live cluster. While it ran, a script opened a page every two seconds and asked a
question every minute, through the public address, as visitors would. Times are UTC.

**A good version is promoted by itself.** Nobody touched anything after the merge.

| | API ([#48](https://github.com/YashedP/TravelAmulet/pull/48)) | AI service ([#48](https://github.com/YashedP/TravelAmulet/pull/48), second try) |
| --- | --- | --- |
| New pod | 05:14:51 | 05:37:09 |
| 10% | 05:14:56 | 05:37:12 |
| 50% | 05:18:22 | 05:40:53 |
| 100% | 05:21:37 | 05:44:33 |
| Failed page requests | 0 | 0 |

The AI service's first try was taken back at 05:17:30, wrongly. That led to the comparison with
the old version ([How a version is judged](#how-a-version-is-judged)).

**A bad version is taken back by itself.** In [#52](https://github.com/YashedP/TravelAmulet/pull/52), 30% of the
answers and of the place pages fail, but only in the cluster, so all tests passed. It was merged at 05:45:06.

| | API | AI service |
| --- | --- | --- |
| New pod | 05:53:51 | 05:53:51 |
| 10% | 05:54:02 | 05:54:07 |
| **Taken back** | **05:56:20, after 2 min 18 s** | **05:57:07, after 3 min** |
| Because of | `failed-requests`: 23 points more than the old one | `failed-answers`: 12 points more |
| Requests it answered, checks included | 86 | 134, of which 33 were questions |
| Of these failed | 20 | 8 |

**What visitors saw:** 3 of the 65 page requests of those minutes failed with an error page, 5%. A reload
helped. The bad AI service failed only questions, and none of the script's three questions in that time met it. Without a gradual release it
would have been 30% of all, until somebody noticed.

**Memory.** With both versions of both services running, `arch` used 4.3 GB of its 7.6 GB, with everything
else on that laptop, and `amulet` 3.2 of 4.9. An AI service took 535 MB, an API 16. The controller needs 44 MB. PostgreSQL had at
most 17 of 47 connections.

## Migrations

The new API runs the migrations when it starts, before it gets a request. From then on, the old
version works on the new schema: for minutes in a good release, and for good after a bad one.

**So a migration only adds. What is no longer used goes in a later release.** For example, to rename a column:

1. Add the new column. The code writes both and reads the old one.
2. Copy the old rows. The code reads the new one.
3. When no running version knows the old column, drop it.

A test (`internal/db/migration_rule_test.go`) refuses drops, renames, changed types, and new
required columns without a default, unless a line `-- contract: ...` says why no running version needs
them. It cannot see everything. Ask in the review:

- Does the **old** code still work after this migration, reads and writes?
- Does the **new** code work when the other service is still old? The AI service writes tables that the API
  creates, and the two are released separately.
- Does a new constraint or unique index refuse something that the old code writes?
- Does it finish within the role's `statement_timeout`, without a long lock?

The same goes for the [contract between the services](internal-api.md): an old API can meet a new AI service, and
the other way round.

## Limits In Memory

The API counts sign-in attempts and API-key requests in its own memory. While two versions run, each has its own
counters, so somebody could get up to twice the attempts, and a new version starts from zero, as with
every deploy before. The limits on questions are in the database and are not affected.

## What It Does Not Protect Against

- **A bug that these numbers do not show.** Wrong places in the right time, a broken sign-in, an answer that
  cites nonsense: status 200. The [answer tests](answering.md) are for that, before the merge.
- **Written answers.** The checks ask for none, because they would cost money. A wrong key only shows
  as search results, for everybody. [The first hour](runbooks/launch-day.md#5-the-first-hour) looks for it.
- **A slow leak.** A version is watched for seven minutes.
- **What is bad in both versions,** because only the difference counts.
- **What only happens under load.** The checks are one question at a time.
- **Its own weight.** The checks ask about 70 questions on the same laptop, so a release makes answers a little slower
  for everyone while it lasts.
- **A bad migration,** which hurts the old version too.
- **The website, the pipeline, and the workers.** They are replaced at once.
- **The first tenth.** Someone meets the bad version before it is noticed.

## When I Would Not Build This

- **For this site, a rolling update with a readiness check would do.** It has few visitors, and going back takes a
  minute by hand. I built it to learn how it works and where it stops.
- **Without traffic, a gradual release is mostly a test in production.** A tenth of three visitors is
  nobody. What decides here are the checks, and the same checks could run before any visitor is let in
  (blue-green), which is simpler and exposes nobody. A gradual release pays off when real requests differ from
  what a test can think of.
- **It needs two versions at once.** That is memory, a schema that fits both, and a contract that fits both. In a
  small team the last two cost more than the tool.
- **The control plane pays too.** Argo Rollouts brings 38,000 lines of schema, which k3s keeps in memory. That
  took it over its limit ([the story](platform.md#the-control-planes-memory)).
- **The judge must be trusted.** Prometheus is now part of every deploy. When it is down, nothing is released.
