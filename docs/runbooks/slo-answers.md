---
title: "Answers are slow or fail"
description: "Runbook for TravelAmuletErrorBudgetBurn"
order: 2
---

# Answers are slow or fail

**Alert:** `TravelAmuletErrorBudgetBurn` with `slo=answers`

**What it means.** 95% of questions should show their first places within 3 seconds. A failed answer counts as late.

**What the visitor sees.** The table of places stays empty for longer than usual, or "could not be loaded".

## First Checks

1. Which step is slow? Dashboard TravelAmulet, "Time of each step" and "Slowest 5% of searches, by stage". `check` is the climate, `rerank` the laptop's processor.

2. Is the AI service up, and is it busy?

   ```bash
   kubectl -n travelamulet get pods -l app.kubernetes.io/name=ai
   kubectl -n travelamulet top pod -l app.kubernetes.io/name=ai
   ```

3. What does it say?

   ```bash
   kubectl -n travelamulet logs -l app.kubernetes.io/name=ai --tail=-1 --since=30m | grep -E '"level": ?"(WARN|ERROR)"' | tail -20
   ```

## Likely Causes

- **Written answers were turned on.** Their places wait for two calls of the model ([the 3 seconds](../reliability.md#written-answers-and-the-3-seconds)). In "Time of each step", `read` and `select` are then the slow ones.
- **Open-Meteo is slow.** A place that nobody has asked about has no stored climate, and the answer waits for it, up to 3 seconds on top of the search. Seen on 23 December 2026: 1 second of search, 3 of waiting. The log then says `climate source failed`.
- **Many questions at once.** Re-ranking runs one at a time and manages about 50 a minute. More than that are answered without it, and from about 150 a minute answers are late ([Load test](../load-test.md)).
- **An embedding run on the same laptop** takes two of its eight threads.
- **The laptop is busy with its other work.** `kubectl top node arch`.

## Undo

A slow step after a deploy: revert it. A backfill in the way: pause the workers, see [Operating](../live-updates.md#operating).

## When To Do Nothing

There were only a handful of questions, all about places nobody had asked for before. Their climates are stored now.
