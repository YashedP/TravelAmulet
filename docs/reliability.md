---
title: "Reliability"
description: "The targets, the alerts, and what they are for"
order: 11
---

# Reliability

## The Targets

**These numbers are proposals and wait for the owner's yes.**

| Target | A good event | Proposed | Measured when it was chosen |
| --- | --- | --- | --- |
| `availability` | The API answered with anything but 500 to 599 | 99% | None on places, changes, or answers in the first day. A 500 came from sign-in mail, which has no key yet, and a 502 from `/v1/hello` |
| `answers` | The first places came within 3 seconds, [judged or not](#written-answers-and-the-3-seconds) | 95% | Half within 1.6 s. Missed for places without a stored climate until 24 December, when [answers stopped waiting for it](load-test.md#a-question-about-a-new-place). Still missed [while the workers are busy](load-test.md#while-the-workers-are-busy) |
| `freshness` | An edit was searchable within 10 minutes | 99% | 95% within 16 seconds, the slowest 119 |
| `pipeline` | A minute in which nothing was stuck | 99% | No bad minute in the first hours |

All look back 30 days. Where the numbers come from:

- **99% and not 99.9%:** one VM, one database, and a laptop on Wi-Fi whose loss still costs a minute and a half. 99.9% would leave 43 minutes a month, and
  one evening's repair takes longer. A target that is always missed teaches people to ignore it.
- **3 seconds** is about twice the usual time, and the point where people start to doubt that something is
  happening. The text of a written answer comes later and has no target yet.
- **10 minutes** is far above what is measured. It is what a visitor would notice.

### Written Answers And The 3 Seconds

The numbers above are from search results. A written answer shows places twice: first
the [candidates](public-api.md#candidates), which search found, and then the choice of the model.

**"The first places" are the first ones a visitor can read,** so candidates count. That is what the target is for: 3 seconds is when people
doubt that something is happening.

| Metric of the API | Measured at | One value for |
| --- | --- | --- |
| `travelamulet.answer.time_to_first_places` | `candidates` or `places`, whichever comes first | Each answer that showed places, except from the cache, which none of the three counts. **This is the target** |
| `travelamulet.answer.time_to_places` | `places`: the choice, or the results of a search without a model | Each answer with that event |
| `travelamulet.answer.time_to_candidates` | `candidates` | Each written answer that had them |

**The rule still reads the second one.** Without a model all is the same, because then there are no candidates. With one, it would call most
written answers late. [The change is written down](runbooks/launch-day.md#pending-the-rule-for-the-first-places) and waits for the owner.

**Candidates can be late too.** One call of the model, `read`, comes before the search. That leaves it about 1.4 seconds. If a
model needs longer, the alert speaks with the new rule as well, and rightly.
[Choosing the model](launch-model-choice.md#speed-and-the-3-seconds) says how to measure it beforehand.

## The Error Budget

A target of 99% allows 1% to go wrong. Of 100,000 requests, 1,000 may fail. That is the budget, and it is
there to be spent: on deploys, on tests, on changes. When it is used up, the next work is reliability and not
a feature.

The alerts ask **how fast it is being spent**. A burn rate of 1 uses exactly the budget in 30 days.

| | Burn rate | Looks at | The budget lasts |
| --- | --- | --- | --- |
| Fast | 14.4 | The last hour, and the last 5 minutes | 2 days |
| Slow | 6 | The last 6 hours, and the last 30 minutes | 5 days |

The long window says that it matters, and the short one that it is still going on. Both also ask for at
least five bad events, because on a quiet site one slow answer can be all of the hour's answers.

**Counting on a quiet site.** The usual functions `rate()` and `increase()` never see the first event of a new
counter, and here the first is often the only one. The rules count each minute's new events and add them up.

**A target is slow to speak on a quiet site.** On 24 December 2026 three of eleven questions failed and two were late. The target counted
all five: 56% bad in that hour. Its fast alert for `answers` needs 72%, and its slow one 30% over six hours, where 140 questions from a load test
and a drill diluted them to 27%. So failed questions have [an alert of their own](runbooks/questions-failed.md), which counts: three in an hour and
over a tenth. It counts partial answers too, because they [hide a slow search](answering.md#when-a-part-of-the-search-is-slow) from the target.

**What a target does not see:** a visitor who never reaches the API. A check from outside asks both public
pages once a minute for that.

## The Alerts

Two for each target, and 22 for causes. **None makes a sound.** This site has no visitor who needs someone out
of bed, so all are notices, by day and by night. [The runbooks](runbooks/_index.md) have a page for each.

| Kind | Which | Why it is there |
| --- | --- | --- |
| Something visitors feel | The targets, questions that fail, a page that does not answer | These are the ones that count |
| Something that will hurt soon | Disk, certificate, the model's budget, memory kills, a restarted database, connections nearly used up | Time to act before anyone feels it |
| Something nobody would notice | The feed, stuck workers, messages set aside, a hole in the feed, a deploy that hangs, a release that was taken back, re-ranking left out | The site looks fine meanwhile and gets old |
| Something that explains the others | A node, the database, Kafka, the tunnel, a part that does not run, a crash loop | Where to look first |
| The guard | No news from the cluster | Without data the others are silent, and silence looks like health |

The rules, their tests, and the dashboard **TravelAmulet** live with the monitoring stack, in another
repository. The cluster sends its data there itself ([Telemetry](platform.md#telemetry)).

## What The Load Test Showed

[150 questions a minute and 80 page reads a second](load-test.md), the most that was tried. Above 50 questions a
minute some answers come without re-ranking. The database's connections, which gave out first on 23 December,
now have [a share for each process](platform.md#connections). The real traffic is far below both.

## What The Drills Showed

[Each important part was taken away once](failure-drills.md), on 24 December 2026. No edit was lost, and a killed process is back
in seconds. Without the laptop the site is back in about a minute and a half, but about two answers in three then miss the 3 seconds. That
uses up a month's error budget for `answers` in two or three days, so its alert will speak, rightly.

**The alerts came when they should, with one exception:** a full data disk would have raised none. Since the same day
[`DiskLow` watches that disk too](failure-drills.md#7-the-data-disk-fills), so that added none.

**Releases are the other guard.** A new version is [judged before it gets everyone](releases.md), with limits that come from
these targets.

## When I Would Not Build This

- **For a site of this size, a check that asks "is it up?" and an error log would do.** I built the rest to
  learn it, and because the pipeline can stop without anyone noticing.
- **Burn rates need traffic.** With a few questions a day the percentage jumps. Under some thousand events a
  month I would count failures and look at each one.
- **Twenty-odd alerts for one person are many.** They are bearable because all are quiet and each has a page. In a
  team I would let only the targets call someone, and leave the causes on the dashboard.
- **A target needs someone who acts on it.** Without the agreement that a used-up budget stops new features, it
  is only a graph.
- **Four targets are the most I would keep.** The first to go would be `pipeline`: it protects `freshness`, which
  is what people feel.
