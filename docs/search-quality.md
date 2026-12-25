---
title: "Search quality"
description: "How well search finds good places, and why it works the way it does"
order: 7
---

# Search Quality

Measured on 23 December 2026 against the running cluster: 32,687 places, 402,831 passages.

**Is a good place in the top 10 at least about 70% of the time?** Yes. The best version,
`hybrid_rerank`, does it for 89% of the development questions by the original labels, and 94% with
the pooled judgments added. On the 41 held-out questions it is 80% (68% to 93%). The estimate is
above the line there too, but so few questions cannot rule out a value just under 70%.

| Question | Answer |
| --- | --- |
| Which version | `hybrid_rerank`, re-ranking 20 passages |
| Which embedding model | Stay with `bge-small-en-v1.5` |
| Merge short passages | No. The splitter stays as it is, and no reload is needed |
| Is it fast enough | Not quite: 95% of answers take up to 1.59 s, and the target is 1.5 s. Four at once take 4.5 s |
| What helps most next | Turning the region in a question into a limit |

## Method

- **Questions:** 100 development questions, 84 of them with a good answer. The other 50 are held
  out. [`evals/README.md`](../evals/README.md) says how they were made.
- **Labels:** the original ones, and the original ones plus 2,421 pooled judgments. Every place in
  the top 10 of anything compared on this page was judged, with one rubric. MiniLM is the exception.
- **Matches:** *strict* counts only the labelled article. *Family* also counts its direct parent
  and direct children.
- **Ranges** are 95% bootstrap intervals over the questions. Two versions answer the same questions,
  so they are compared by the difference per question, not by whether the ranges overlap.
- **Command:** `evals/run.py`, through the AI service in the cluster.

## The four versions

The question text only, as a visitor types it.

**Original labels, strict match**

| Version | Hit at 10 | Recall at 10 | Recall at 20 | nDCG at 10 | MRR |
| --- | --- | --- | --- | --- | --- |
| `words` | 68% (57% to 77%) | 23% (18% to 28%) | 34% (28% to 40%) | 0.25 (0.20 to 0.31) | 0.45 (0.36 to 0.54) |
| `vectors` | 83% (75% to 90%) | 23% (19% to 27%) | 32% (27% to 38%) | 0.27 (0.22 to 0.32) | 0.51 (0.43 to 0.60) |
| `hybrid` | 86% (79% to 93%) | 28% (23% to 33%) | 39% (33% to 45%) | 0.31 (0.26 to 0.37) | 0.57 (0.49 to 0.66) |
| `hybrid_rerank` | 89% (82% to 95%) | 31% (26% to 36%) | 39% (33% to 45%) | 0.36 (0.31 to 0.42) | 0.63 (0.55 to 0.71) |

**Original labels, family match**

| Version | Hit at 10 | Recall at 10 | Recall at 20 | nDCG at 10 | MRR |
| --- | --- | --- | --- | --- | --- |
| `words` | 74% (64% to 83%) | 24% (19% to 29%) | 37% (31% to 43%) | 0.26 (0.21 to 0.32) | 0.47 (0.38 to 0.56) |
| `vectors` | 88% (81% to 94%) | 25% (21% to 30%) | 36% (31% to 42%) | 0.30 (0.25 to 0.36) | 0.56 (0.48 to 0.64) |
| `hybrid` | 87% (80% to 94%) | 30% (25% to 35%) | 42% (36% to 48%) | 0.34 (0.29 to 0.39) | 0.60 (0.51 to 0.68) |
| `hybrid_rerank` | 90% (83% to 96%) | 32% (28% to 37%) | 42% (36% to 48%) | 0.38 (0.33 to 0.43) | 0.64 (0.56 to 0.72) |

**Original and pooled, strict match**

| Version | Hit at 10 | Recall at 10 | Recall at 20 | nDCG at 10 | MRR |
| --- | --- | --- | --- | --- | --- |
| `words` | 82% (74% to 90%) | 25% (21% to 29%) | 38% (33% to 44%) | 0.33 (0.27 to 0.39) | 0.63 (0.55 to 0.71) |
| `vectors` | 89% (82% to 95%) | 26% (23% to 30%) | 38% (33% to 42%) | 0.36 (0.31 to 0.41) | 0.68 (0.59 to 0.76) |
| `hybrid` | 93% (87% to 98%) | 31% (27% to 35%) | 45% (40% to 50%) | 0.41 (0.36 to 0.47) | 0.74 (0.66 to 0.82) |
| `hybrid_rerank` | 94% (88% to 99%) | 34% (29% to 38%) | 45% (40% to 50%) | 0.47 (0.41 to 0.52) | 0.82 (0.75 to 0.89) |

**Original and pooled, family match**

| Version | Hit at 10 | Recall at 10 | Recall at 20 | nDCG at 10 | MRR |
| --- | --- | --- | --- | --- | --- |
| `words` | 83% (75% to 90%) | 25% (21% to 29%) | 40% (35% to 46%) | 0.33 (0.28 to 0.39) | 0.64 (0.55 to 0.72) |
| `vectors` | 93% (87% to 98%) | 28% (24% to 32%) | 41% (36% to 46%) | 0.39 (0.33 to 0.44) | 0.73 (0.65 to 0.81) |
| `hybrid` | 94% (88% to 99%) | 32% (28% to 36%) | 47% (42% to 52%) | 0.42 (0.37 to 0.48) | 0.75 (0.68 to 0.83) |
| `hybrid_rerank` | 95% (90% to 99%) | 34% (30% to 38%) | 47% (42% to 52%) | 0.47 (0.42 to 0.53) | 0.82 (0.75 to 0.89) |

### What each stage adds

Differences per question, strict match, pooled labels:

| Step | Hit at 10 | nDCG at 10 | Verdict |
| --- | --- | --- | --- |
| `words` to `vectors` | +7 points (-2 to +17) | +0.03 (-0.03 to +0.08) | Not clear |
| `words` to `hybrid` | +11 points (+2 to +19) | +0.08 (+0.05 to +0.12) | Better |
| `vectors` to `hybrid` | +4 points (-4 to +11) | +0.05 (+0.01 to +0.09) | Better order and recall, hits not clear |
| `hybrid` to `hybrid_rerank` | +1 point (-2 to +5) | +0.06 (+0.03 to +0.08) | Better order, hits not clear |

Re-ranking hardly changes *whether* a good place is in the top 10. It puts good places higher: MRR
goes from 0.74 to 0.82. That matters because written answers use the first few places.

About half of the top 10 of `hybrid_rerank` are good places (49%, against 36% for `words`).

**How many passages to re-rank.** Computed on a Mac before the last change to word search, pooled
labels, strict match:

| Passages | Hit at 10 | Recall at 10 | nDCG at 10 |
| --- | --- | --- | --- |
| none | 90% | 30% | 0.42 |
| 20 | 92% | 33% | 0.47 |
| 30 | 94% | 35% | 0.48 |
| 50 | 94% | 36% | 0.49 |

20 gets most of the gain. The time grows with the number, and 20 is already over the target.

### By kind of question

Hit at 10, strict match: original labels, then pooled. With 16 or 17 questions per kind, one
question is 6 points.

| Kind | Questions | `words` | `vectors` | `hybrid` | `hybrid_rerank` |
| --- | --- | --- | --- | --- | --- |
| activity | 17 | 88%, 94% | 88%, 88% | 88%, 88% | 94%, 94% |
| season | 17 | 65%, 82% | 76%, 94% | 76%, 88% | 94%, 94% |
| budget | 17 | 65%, 71% | 76%, 82% | 88%, 94% | 82%, 88% |
| safety | 17 | 65%, 76% | 88%, 88% | 94%, 100% | 94%, 100% |
| combined | 16 | 56%, 88% | 88%, 94% | 81%, 94% | 81%, 94% |

nDCG at 10, the same way:

| Kind | `words` | `vectors` | `hybrid` | `hybrid_rerank` |
| --- | --- | --- | --- | --- |
| activity | 0.39, 0.43 | 0.31, 0.37 | 0.43, 0.49 | 0.44, 0.51 |
| season | 0.26, 0.30 | 0.21, 0.33 | 0.23, 0.33 | 0.32, 0.44 |
| budget | 0.23, 0.30 | 0.28, 0.35 | 0.32, 0.40 | 0.36, 0.42 |
| safety | 0.19, 0.30 | 0.28, 0.38 | 0.31, 0.45 | 0.38, 0.51 |
| combined | 0.19, 0.31 | 0.26, 0.37 | 0.28, 0.39 | 0.31, 0.45 |

### With the regions applied

A perfect question parser would turn "not Germany" into a limit. Here the labelled regions are
sent as limits. Strict match:

| Version | Hit at 10, original | Hit at 10, pooled | nDCG at 10, original | nDCG at 10, pooled |
| --- | --- | --- | --- | --- |
| `words` | 77% (68% to 86%) | 89% (82% to 95%) | 0.32 (0.26 to 0.38) | 0.42 (0.37 to 0.48) |
| `vectors` | 87% (80% to 94%) | 93% (87% to 98%) | 0.30 (0.25 to 0.35) | 0.39 (0.34 to 0.44) |
| `hybrid` | 90% (83% to 96%) | 98% (94% to 100%) | 0.35 (0.30 to 0.41) | 0.47 (0.42 to 0.52) |
| `hybrid_rerank` | 92% (86% to 96%) | 96% (92% to 100%) | 0.39 (0.34 to 0.44) | 0.51 (0.46 to 0.56) |

Of the 84 questions, 62 name a region. For those, limits raise nDCG at 10 of `hybrid_rerank` from
0.46 to 0.53.

### Questions without a good answer

The score of the first place, from `hybrid_rerank` on 16 unanswerable and 84 answerable questions:

| First place scores below | Unanswerable | Answerable |
| --- | --- | --- |
| 0.05 | 2 of 16 | 7 of 84 |
| 0.2 | 4 of 16 | 13 of 84 |
| 0.5 | 5 of 16 | 21 of 84 |
| 0.9 | 12 of 16 | 42 of 84 |

**No threshold separates them.** A cut that declines most unanswerable questions also declines half
of the good ones. The written answer has to decide from the text of the passages.

## Time

100 development questions per version, asked from a Mac through a port-forward, 20 places each.

| Version | One at a time, median | 95th percentile | Four at once, median | 95th percentile |
| --- | --- | --- | --- | --- |
| `words` | 0.23 s | 0.47 s | 0.31 s | 0.60 s |
| `vectors` | 0.25 s | 0.37 s | 0.25 s | 0.43 s |
| `hybrid` | 0.36 s | 0.63 s | 0.51 s | 1.03 s |
| `hybrid_rerank` | 1.19 s | 1.59 s | 3.91 s | 4.51 s |

- **The target of 1.5 s is missed by a little.** A second run gave 1.58 s. The service's own log
  gives 1.48 s, so the rest is the way to the Mac.
- An earlier run had a 95th percentile of 7.3 s for `hybrid_rerank`. It ended 17 seconds before new
  pods started, so the node was probably fetching images. That was not proven.
- **Re-ranking is the cost:** 0.85 s of the 1.19 s. Word search takes 0.20 s and vector search
  0.17 s, at the same time.
- **Re-ranking does not run in parallel**, so four visitors at once wait for each other. Before
  real traffic, use fewer passages, or fall back to `hybrid` when requests are waiting.

**After the changes of 24 December 2026** (limits in the database, 5,922 pages brought up to date, and no
stubs), one at a time: `hybrid_rerank` 1.33 s, and 1.69 s for the 95th percentile. The same way of
measuring gave 1.28 s and 1.73 s just before. Hit at 10, pooled and strict, went from 94% to 93% and nDCG at 10
from 0.47 to 0.46, with 15 places in the top tens that nobody has judged instead of 4. That is noise
and new pages. During somebody else's load test the same run took 1.97 s and 3.82 s.

**With more memory for PostgreSQL,** since 16:49 UTC on the same day, 768 MB of shared buffers instead of 384: `hybrid_rerank` 1.20 to 1.21 s, and 1.52 to
1.57 s for the 95th percentile, over three runs. Just before, it was 1.24 to 1.26 s and 1.64 to 1.65 s
([the comparison](platform.md#limits-in-the-database)). The target of 1.5 s is still missed by a little.

## Five Seconds For A Word Search

On 24 December 2026, between 21:40 and 21:49 UTC, a reviewer asked eleven questions on the live site, one at a time. Three failed
at the limit of 5 seconds, and one more took 4.4. Nothing else ran. The traces say the same for all four: **word search**
took 3.6 to 4.9 seconds, while the embedding took 0.03 and vector search 0.2 to 0.5.

**Two faults, and a cold disk that showed them:**

1. **A wrong plan for large regions.** The limit was `place_id IN (SELECT unnest(...))`. PostgreSQL does not look into that array and
   expects 200 places. For so few, it is right to read every passage of each place and compare the words. Europe has 9,077 places. The
   repaired query passes the array itself, so the planner sees its length and starts from the word index.
2. **No bound on the candidates.** "Where can I see the northern lights without driving?" has only common words, so the rarest one
   alone chose the candidates: 13,000 passages with "north" in them. Now the rarest pairs do. And whatever the question, parts are added,
   rarest first, only until chance alone would find 1% of the passages.

| Question | Limits | Pages read before | After | From memory, before | After |
| --- | --- | --- | --- | --- | --- |
| Long, 389 characters | Europe, 9,077 places | 266,423 | 13,687 | 1.5 s | 0.22 s |
| Long, 307 characters | Europe | 262,704 | 13,375 | 1.0 s | 0.18 s |
| "Which countries in South America..." | 1,504 places | 33,584 | 3,933 | 0.05 s | 0.03 s |
| "Where can I see the northern lights..." | none | 48,095 | 23,428 | 0.13 s | 0.06 s |

A page that is not in memory costs about 0.2 ms, one after the other. Asked again an hour later, and minutes after it had been read from memory, the second question still took
**7.1 seconds** with the old query, for 28,972 pages from the disk. That is why the same question failed and then worked: the first try had
brought the pages into memory.

**Why this page did not show it.** The questions here are sent without limits. An answer reads the region from the question and sends it
as one. With the labelled regions the old query was slow too, but only the scores were written down.

**Before and after,** through the service: the 93 development questions that search and seven of the reviewer's, each with the limits that an answer reads from
it. Seconds in the service, median, 95%, and slowest. `/v1/search` leaves nothing out, so these are whole searches:

| | Reviewer's 7 | Failed | Development 93 | Word search, development |
| --- | --- | --- | --- | --- |
| Before, two runs | 1.6, 5.0, 5.0 | 3 of 14 | 1.2, 1.7 to 1.9, 2.2 | 0.16, 0.42 to 0.47, 0.64 |
| **After, two quiet runs** | 1.2 to 1.3, 1.7 to 1.8, 1.8 | 0 of 14 | 1.2 to 1.3, 1.6, 1.9 to 2.2 | 0.17, 0.43 to 0.46, 0.67 |
| After, an hour and a half without questions | 0.9, 1.6, 1.6 | 0 of 7 | 1.4, 2.2, 3.1 | 0.21, 0.65, 0.94 |
| After, a minute after PostgreSQL had restarted | 1.5, 2.8, 2.8 | 0 of 7 | 1.3, 2.1, 3.5 | 0.19, 0.63, 1.0 |
| After, while another VM wrote 45 MB a second to the same disk | 1.2, 1.6, 1.6 | 0 of 7 | 1.4, 2.5, 3.9 | 0.28, 1.2, 2.9 |

- **An ordinary question gained little.** The gain is that no question is far slower than the others.
- **The reviewer's questions had been asked five minutes before the "hour and a half" run,** so only its development column shows cold searches. In
  those first five minutes, cold and with a release running, all seven were answered, the slowest after 3.3 seconds and without re-ranking.
- **The disk is the weak spot that is left.** It is shared with another VM of the same machine. In an answer, a list that takes longer than 1.5 seconds is now
  [left out](answering.md#when-a-part-of-the-search-is-slow).
- Runs during a release are not in the table. They were slower, because two copies of the service share the laptop.

**The scores are the same** as before, to the last digit shown, on the development questions with and without limits.

**What it was not:** the second, retired index version (36 of its pages were read all evening, and no plan mentions it), locks (reading takes
none that an edit holds), the model, or the connections.

## Embedding model

Exact search over all vectors on a Mac, so only the models differ. Both saw the same passages, and
the unlabelled places of both were judged.

| Strict match | `bge-small-en-v1.5` | `bge-base-en-v1.5` | Difference per question |
| --- | --- | --- | --- |
| Hit at 10, original | 85% | 82% | -2 points (-12 to +7) |
| Hit at 10, pooled | 90% | 94% | +4 points (-4 to +11) |
| Recall at 10, pooled | 26% | 29% | +3 points (+0 to +6) |
| nDCG at 10, original | 0.27 | 0.27 | -0.00 (-0.04 to +0.03) |
| nDCG at 10, pooled | 0.36 | 0.37 | +0.01 (-0.02 to +0.05) |
| Size of the vectors | 309 MB | 619 MB | 2 times |
| Vector index | 450 MB | about 800 MB (estimate) | 1.8 times |
| Model file | 66 MB | 218 MB | 3.3 times |
| Speed on the Mac | 188 passages per second | 57 passages per second | 36 minutes against 2 hours |

**Other small models,** on 24 December 2026, with 403,818 passages, the same exact search, and 325 more judgments:

| Strict match | `bge-small-en-v1.5` | `snowflake-arctic-embed-s` | `all-MiniLM-L6-v2` |
| --- | --- | --- | --- |
| Hit at 10, original | 85% | 82% | 76% |
| Hit at 10, pooled | 89% | 94% | 85% |
| nDCG at 10, original | 0.27 | 0.30 | 0.22 |
| nDCG at 10, pooled | 0.36 | 0.38 | 0.28 |
| Places in the top 10 not judged | 0 | 0 | 347 |

Arctic is ahead by less than the questions can prove: +5 points (-4 to +13) and +0.02 (-0.02 to +0.06). MiniLM is
clearly behind on the original labels too, so its places were not judged. On the cluster, with word search and re-ranking, [it is a
tie](model-switch.md#which-model).

**Stay with the small model.** The larger one finds slightly more good places, and nothing else is
clearly better. Its index would not fit into PostgreSQL's 768 MB of shared buffers. The small one does. Merging with word search brings more than the larger model does, at no such
cost.

The approximate index loses almost nothing: exact search with the small model gives 90% and 0.36,
and the index in the cluster 89% and 0.36.

## Short passages

A passage has 119 words on average, and 20% have fewer than 30. Two ways of joining short
neighbours, up to 300 words, were tried with the small model and exact search:

| | As now | Joined within a section | Joined across sections |
| --- | --- | --- | --- |
| Passages | 402,831 | 390,681 | 255,486 |
| Words, average | 119 | 123 | 189 |
| Hit at 10, original | 85% | 82% | 82% |
| Hit at 10, pooled | 90% | 90% | 92% |
| Recall at 10, pooled | 26% | 26% | 25% |
| nDCG at 10, pooled | 0.36 | 0.35 | 0.34 |

**Do not merge.** Neither is clearly better at anything, and recall and order are a little worse.
Joining across sections would make the index a third smaller. That is the only reason to look at it
again. This was tested for vector search only.

## Passages that only point elsewhere

"See the Districts articles for listings." says nothing, and 138 of 402,972 passages are like that
(0.03%). Search has left them out since 24 December 2026. The 100 development questions before and after,
`hybrid_rerank`, 20 places with 3 passages each, on the cluster:

| | With them | Without |
| --- | --- | --- |
| Shown anywhere | 1, at place 16 | 0 |
| Hit at 10, pooled, strict | 94% | 94% |
| Recall at 10, pooled, strict | 33% | 33% |
| nDCG at 10, pooled, strict | 0.47 | 0.47 |
| Time, median and 95% | 1.27 s, 1.62 s | 1.29 s, 1.71 s |

No top ten changed. **So this does not make search better on these questions.** It keeps an empty source
off the page for questions like "hotels in Honolulu", which the set does not have, and costs nothing.
The other very short passages stay: "Tricycles are the main form of transportation" is an answer.

## Where it fails

The 15 development questions with the lowest nDCG at 10 (`hybrid_rerank`, pooled, strict), read one
by one. In five of them no good place is in the top 10: act-019, bud-019, bud-021, com-014, and
sea-005.

| Cause | Questions | Example |
| --- | --- | --- |
| **The region is ignored, or a "not" is read as a "yes"** | 7: act-019, bud-021, com-011, saf-010, sea-004, sea-010, sea-014 | "Christmas markets, not Germany": 9 of 10 results are Germany or places in it |
| **A judgement the article words differently, or gives as a number** | 4: bud-001, bud-011, bud-019, sea-005 | "I hate heat and I hate cold": the Medellín article says "city of the eternal spring", and it is not found |
| **Several conditions, and one loud word wins** | 2: com-001, com-014 | "Flying from chicago or london": five results are Chicago, parts of it, or London |
| **The right topic without the fact that counts** | 2: act-006, act-025 | "At least 500 species": parks with birds, but far fewer |

- **Regions as limits help the whole first group.** All seven improve, and all have a good place in
  the top 10. The Christmas market question goes from 0.10 to 0.76.
- Climate questions should use the climate table, not prose.
- Limits do not help the other three groups. Splitting a question into its conditions may.

## Weaknesses of this measurement

- **One kind of judge.** All labels and judgments were made by language models of one family. Only
  the 30 questions in `REVIEW.md` are set aside for a person to check.
- **Agreement is measured, but not between independent judges.** 242 pairs (10%) were judged again
  without the first grade in sight. The grade was the same for 95.5%, and "good or not" for 97.5%
  (kappa 0.91). For the 183 pairs of the first session it was 94.0% and 96.7%. For the 59 of the
  second session it was 100%, but the same judge had seen them within the hour, so that number says
  little. The first grades were kept, wrong ones included: "Red Sea Coast" for sea-014 is graded 0
  and should be higher.
- **The judge knew the aim of the work**, though not which version had found a place.
- **Pooling favours what was pooled.** A new version will find places nobody has judged, and they
  count as misses until they are.
- **Recall is low by construction.** A question has 15 known good places on average, and only 10
  can be in the top 10. Ranks 11 to 20 were not judged, so recall at 20 is a lower bound.
- **Development numbers are optimistic.** The rules of word search were chosen on these questions.
- **Small samples.** With 84 questions, differences under about 5 points are noise.
- **Invented questions**, in English. Real visitors may ask differently.
- **A hit is a low bar.** One good place among ten is enough for it. nDCG and the share of good
  places say more about what a visitor sees.

## The held-out questions

Run once, on 23 December 2026, after every choice above was made: `hybrid_rerank`, 20 passages,
question text only, original labels only. Only totals were looked at.

| Match | Hit at 10 | Recall at 10 | Recall at 20 | nDCG at 10 | MRR |
| --- | --- | --- | --- | --- | --- |
| strict | 80% (68% to 93%) | 34% (25% to 42%) | 43% (34% to 51%) | 0.36 (0.28 to 0.45) | 0.55 (0.43 to 0.68) |
| family | 83% (71% to 93%) | 36% (28% to 45%) | 47% (39% to 55%) | 0.39 (0.30 to 0.48) | 0.58 (0.46 to 0.70) |

- 41 of the 50 have a good answer. The 9 others are unanswerable.
- By the same labels, development questions score 89% (strict) and 90% (family). The drop to 80%
  and 83% is within the noise of so few questions, and also what tuning on development questions
  would cause.
- Season and activity questions all have a hit. Budget and safety questions have 5 of 8 each, and
  safety has the lowest nDCG at 10 (0.15).
- 295 places in these top tens are not labelled. They count as misses, as they did on the
  development questions before pooling.
