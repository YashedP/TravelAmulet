---
title: "Questions fail"
description: "Runbook for TravelAmuletQuestionsFail"
order: 26
---

# Questions fail

**Alert:** `TravelAmuletQuestionsFail`

**What it means.** Within an hour at least three questions, and more than a tenth of them, ended without places by our fault, or with
places that only a part of the search found.

**What the visitor sees.** "The search took too long" or "Search does not work", and a button to try again. The question does not count toward their limit.
Or places, with a note that a part of the search is missing.

## First Checks

1. Why? In Prometheus: `sum by (failure, partial) (travelamulet_answers_total)`.

   | `failure` | Meaning |
   | --- | --- |
   | `timeout` | Neither word search nor vector search found something within 5 seconds |
   | `search_unavailable` | The AI service or the database did not answer, or broke the contract |
   | `none`, with `partial="true"` | One of the two was too slow or failed, and the other one found the places |
   | `internal` | A fault in the API, such as a limit that could not be read |

2. Which stage? In Tempo, open one and look at the children of `search`:

   ```text
   {name="answer question" && span.travelamulet.answer.outcome="failed"}
   ```

3. Is the database slow? It logs what takes over a second:

   ```bash
   kubectl -n platform logs postgres-0 --since=1h | grep duration
   ```

4. Do searches go on without a part? `travelamulet_search_left_out_total` by `search_stage` and `search_left_out_reason`.

## Likely Causes

- **A question whose word search reads very much from the disk.** That was the cause on [24 December 2026](../search-quality.md#five-seconds-for-a-word-search). Look at its plan with `EXPLAIN (ANALYZE, BUFFERS)` as `travelamulet_reader`.
- **PostgreSQL has just started** and has little in memory.
- **The AI service or the database is down.** Then other alerts speak too.

## Undo

After a deploy: revert it. Otherwise there is nothing to undo.

## When To Do Nothing

The failures lie in the few minutes of a restart or a drill, and questions work again.
