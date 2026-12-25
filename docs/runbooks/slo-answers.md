---
title: "Answers are slow or fail"
description: "Runbook for TravelAmuletErrorBudgetBurn"
order: 2
---

# Answers are slow or fail

**Alert:** `TravelAmuletErrorBudgetBurn` with `slo=answers`

**What it means.** 95% of questions should show their first places within 3 seconds. A failed answer counts as late.

Failed questions raise [an alert of their own](questions-failed.md) much earlier: this one needs 30% to 72% bad ones.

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

- **Written answers were turned on, and the rule still counts the choice.** It comes after two calls of the model, while the visitor already reads the candidates ([the 3 seconds](../reliability.md#written-answers-and-the-3-seconds)). Look at `travelamulet_answer_time_to_first_places` before anything else. When that is late too, the step `read` is slow.
- **Not Open-Meteo any more.** Until 24 December 2026 an answer waited up to 3 seconds for the climate of a new place. Now [nobody waits for it](../tools.md#nobody-waits-for-it).
- **The laptop is away.** The AI service then runs on `amulet`, where about two answers in three take over 3 seconds ([drill](../failure-drills.md#what-the-site-is-like-without-the-laptop)). When the laptop is back, [move it back by hand](node-not-ready.md#afterwards).
- **Many questions at once.** Re-ranking runs one at a time and manages about 50 a minute. More than that are answered without it, and from about 150 a minute answers are late ([Load test](../load-test.md)).
- **An embedding run on the same laptop** takes two of its eight threads.
- **The laptop is busy with its other work.** `kubectl top node arch`.

## Undo

A slow step after a deploy: revert it. A backfill in the way: pause the workers, see [Operating](../live-updates.md#operating).

## When To Do Nothing

There were only a handful of questions, all while the workers were busy or a release was running, and that is over.
