---
title: "Changing the embedding model"
description: "How search moves to another model while people use it, and back"
order: 14
---

# Changing The Embedding Model

Done on 24 December 2026, on the live cluster: from `bge-small-en-v1.5` to
`snowflake-arctic-embed-s` and back, while edits kept coming.

| | To the new model | Back |
| --- | --- | --- |
| Searches during it, 2 a second for 9 minutes | 1,080 | 1,080 |
| **Failed** | **0** | **0** |
| Searches that mixed the two versions | 0 | 0 |
| Served by the other version from | 15:27:02 UTC | 15:45:44 UTC |

**The original model is active again.** The new one was a little better on the questions, by less than
they can prove, and its file is twice as large.

**Two indexes do not fit in memory here, and that cost something.** Searches got slower, and three of about
8,500 were given up after 5 seconds: one while the index was built and two between the switches, when both
versions were searched in turn. See [What It Cost](#what-it-cost).

## The Procedure

One [index version](search-data.md#one-table-per-index-version) per model, each with its own table. Commands
run from `ai/`, with the database's port forwarded, unless they say `kubectl exec`.

1. **Compare on your own machine first,** with exact search and the `dev` questions
   ([how](search-quality.md#embedding-model)). It costs the cluster nothing.
2. **Put the model in the image:** `MODELS` in `embedding.py` and `SOURCES` in `models.py`, with a pinned
   revision. Merge, and wait until the [release](releases.md) is through. From now on every worker can
   embed with both. A version whose model a worker lacks gets no live edits.
3. **Create and fill the version.** From its first second, workers write every edit to it as well.

   ```bash
   uv run python -I -m travelamulet_ai.embed build --model snowflake/snowflake-arctic-embed-s --coreml
   ```

   It embeds what is missing, builds the vector index, and marks the version `ready`. After any break, run it again.
4. **Wait for the model.** Within 15 seconds the AI service loads it: `model loaded` in its log.
5. **Compare through the service.** Nobody else gets the new version yet.

   ```bash
   uv run python -I ../evals/run.py --run --url http://localhost:18000 --index 2
   ```

6. **Look before you switch:** no release is running, and `embed list` says `0 vectors missing` for both.
7. **Switch.** It takes four seconds, nearly all of it Python's start.

   ```bash
   POD=$(kubectl -n travelamulet get pods -l app.kubernetes.io/name=ai -o name | head -1)
   kubectl -n travelamulet exec $POD -- python -I -m travelamulet_ai.embed activate 2 --keep-old
   ```

8. **To go back,** the same with `activate 1 --keep-old`. It works at once, because the old version still gets every edit.
9. **When you are sure,** `embed retire N` for the one that lost. Its model leaves the memory, and edits no
   longer fill it. `embed drop N` deletes the table. Wait a minute after the switch, so that no search still reads it.

**Do not remove a model from the image** while a version of it is active: search would answer 503. The same goes for
taking back a release to an image from before step 2.

## Why No Edit Is Lost

The bulk copy works from a list of passages that is old after a minute. Edits go on.

| What could go wrong | Why it does not |
| --- | --- |
| A page is edited after the list was made | The worker writes its new passages to every version that is `building`, `ready`, or `active`, in the transaction that stores the page |
| A passage is deleted while the model runs | The insert joins `passages`, so its vector is not written |
| Both write the same passage | The first one wins. Id and vector both follow from the text, so both are the same |
| **A version joins while a worker runs the model** | The worker had read the list of versions before and would write only to those. So its transaction locks `index_versions` in `SHARE` mode and looks again. If a version has joined, it does the page again |
| An edit is being stored during the switch | The switch needs a lock that the `SHARE` lock refuses, so it waits for that page. Then it counts the missing vectors and refuses if there is one |

The fourth row was a real hole until this drill. A page edited in the seconds in which a version came
back from retirement could have stayed without vectors in it for good.

**What was seen:**

- 245 edits of 142 pages arrived between the creation of the new version and its retirement. All 4,073 passages
  of these pages were in both versions. Many had 15 to 26 tokens, and the bulk copy, which starts with the longest, was
  nowhere near them when they appeared.
- At both switches 0 of 405,280 passages lacked a vector, in either version.
- One vector was missing in the retired version within a minute, as it should be.

**The index is built with `CREATE INDEX CONCURRENTLY`.** A plain build forbids writing to the table until it is done, here 45
minutes. A page is written to all versions in one transaction, so every edit would have waited, also in the active
version. 21 edits arrived in the first half hour of the build. Half were searchable within 5 seconds, the slowest after 22.

## Why No Search Sees Half An Index

- A search reads the active version once. The model and the table follow from it.
- `activate` changes two rows in one transaction, and accepts only a complete version with a finished index.
- The service keeps the model of every `ready` version in memory, so the first search after a switch does not wait for it.

Each of the 2,160 results was compared with a run against one version only: every one matched the version
it named, with at least 8 of its 10 places the same. The two versions share 7 of 10 on average, so that alone would let
some mixtures pass. The code rules them out, and a test switches ten times under 80 searches.

A trace shows it too. The span `search` has `search.index.id` and `search.index.model`; they change from 1 to 2 between
one search and the next.

**The answer cache** compares an answer's `index_version` with the active one, so old answers stop at the switch, and
are valid again after going back. This could not be seen live: only answers that a language model wrote are cached, and none is
connected yet. A test covers it.

## Timeline

| UTC | |
| --- | --- |
| 07:05 | Version 2 created. The Mac's GPU embeds about 100 passages a second |
| 07:25 | The Mac ran out of memory and stood still. The port-forward broke, and the build with it |
| 07:47 to 07:56 | 303,131 vectors from the comparison of step 1 loaded instead, 1,024 at a time |
| 08:01 to 14:24 | Nothing: the Mac slept. The workers went on filling both versions |
| 14:28 | The last 1,579 passages embedded |
| 14:28 to 15:13 | Vector index, 2,721 s |
| 15:14 to 15:22 | Comparison through the service |
| 15:27:02 | **Version 2 active** |
| 15:45:44 | **Version 1 active** |
| 15:53 | Version 2 retired. Its table stays: 0.8 GB on a disk with 49 GB free |

The time that counts is about two hours: 65 minutes for the vectors, 45 for the index, and the rest for looking.

## What It Cost

| MiB, highest seen | PostgreSQL, own | PostgreSQL, shared | AI service | A worker | Available on `amulet`, lowest |
| --- | --- | --- | --- | --- | --- |
| Before | 62 | 414 | 492 | none ran | 2,452 |
| Writing vectors | 88 | 414 | 495 | 371 | 2,338 |
| Building the index | 316 | 414 | 515 | 414 | 1,927 |
| Both versions ready, comparing | 92 | 414 | 692 | 370 | 2,132 |
| First switch | 106 | 414 | 656 | 537 | 2,129 |
| Second switch | 114 | 414 | 686 | 369 | 2,096 |

Nothing was killed. At the worst moment 730 of PostgreSQL's 1,024 MiB could not be taken back. The worker's limit
went from 600 to 800 MiB for two models.

| Time of a search in ms, half and 95% within | `vectors` | `hybrid_rerank` |
| --- | --- | --- |
| An ordinary minute | 233, 468 | 1,017, 1,587 |
| Building the index | 475, 883 | 1,382, 2,375 |
| 3 minutes before the first switch | 290, 535 | 1,270, 1,858 |
| 30 seconds after it | 328, 520 | 1,448, 2,964 |
| The 5 minutes after that | 415, 634 | 1,435, 2,375 |
| 3 minutes before going back | 270, 507 | 1,330, 2,273 |
| 30 seconds after it | 291, 471 | 1,159, 1,825 |
| The 5 minutes after that | 405, 650 | 1,352, 1,894 |
| Afterwards, one version again | 263, 477 | 1,145, 1,654 |

The first row was asked once every two seconds and the others, but for the second, four times as often. In 30 seconds there are only 15
re-ranked searches.

**Memory is the whole reason.** One vector search reads about 3,400 pages, the same in both versions. From
PostgreSQL's own 384 MB that takes 4 ms, and from outside it about 250 ms. One index has 452 MB, so not even one fits.

**The three failures** were one question, the longest of the hundred. Its word search takes a second at best. When the
two indexes push the passages out of memory it takes four, and the search ends at its limit of 5 seconds. It
happened with either version active.

**The limit of 1 GiB was not raised for this.** That restarts PostgreSQL, which is downtime, and downtime
is what the drill was to avoid. **An hour after the second switch, at 16:49 UTC, it was raised after all:** 768 MB of shared buffers in a container
of 1.5 GiB. That holds one index and not two. [Measured](platform.md#limits-in-the-database), the vector search
became clearly faster and the whole search 4%. Every number on this page is from before, with 384 MB. For two indexes it would take about 1 GB
of shared buffers, which was not tried.

## Which Model

The `dev` questions through the service, `hybrid_rerank`, every place in both top tens judged:

| Strict match | `bge-small-en-v1.5` | `snowflake-arctic-embed-s` | Difference per question |
| --- | --- | --- | --- |
| Hit at 10, original | 88% | 89% | +1 point (-4 to +6) |
| Hit at 10, pooled | 93% | 96% | +4 points (0 to +8) |
| Recall at 10, pooled | 32% | 34% | +2 points (0 to +4) |
| nDCG at 10, pooled | 0.46 | 0.48 | +0.02 (-0.01 to +0.04) |
| MRR, pooled | 0.81 | 0.80 | -0.01 (-0.05 to +0.04) |
| Model file | 66 MB | 133 MB | 2 times |

**A tie, so the original stays.** If a later, larger question set confirms the small gain, the way there is short.
[Search quality](search-quality.md#embedding-model) has the exact search over three small models.

## What Would Differ

**A model with other dimensions.** The procedure is the same, because each version has its own table and column type. With 768, table and
index are twice as large, about 1.6 GB a version, and here most of the index would be read from disk. The index build would
take far longer, because less of the graph fits in its 256 MB.

**Another vocabulary.** Passages are cut by the token counts of bge. Arctic shares its vocabulary. A model that counts
otherwise or reads less, such as MiniLM with 256 tokens, would cut off long passages, and needs another split: then the
passages change too, and one table of vectors beside the other is not enough.

**Ten times the data,** four million passages:

- An index of 4.5 GB. The database needs a machine whose memory holds two of them, or a second database for the new one.
- Eleven hours for the vectors on this Mac. It would be a job on a rented GPU.
- The index build is the hard part: with the graph in memory perhaps an hour, and without it days.
- `activate` counts missing vectors under its lock. A second now, perhaps ten then, in which edits wait and searches do not.
- I would move a share of the searches first, as a [release](releases.md) does, and not all at once.

## What This Does Not Show

- **A first search on a cold index.** The comparison had read the new index a few minutes before. Do step 5 last, as a warm-up.
- **Many visitors.** It was two searches a second.
- **A bulk copy through Kafka.** Edits went through it, the bulk did not. The [workers would need](live-updates.md#measured) about 12 hours.
- **A switch during a release.** None was running.

## What I Would Say In An Interview

1. I changed the embedding model of a live search and changed it back, with no failed search in 2,160 during the two switches, by
   building a second index beside the first and moving a pointer in one transaction.
2. The hard part was not the switch but the edits that arrive during hours of building, so the workers write to both versions, and a lock
   makes sure that no page slips through at the moment a version joins.
3. It was not free: two indexes did not fit in memory, searches got slower, and three of about 8,500 timed out outside the
   switches.
4. The new model was slightly better and not provably so, so I went back to the old one, and I count that as the drill working.
5. This is one database and light traffic; at ten times the size I would build the index on another machine and move the traffic in
   steps.
