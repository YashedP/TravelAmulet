---
title: "Messages were set aside"
description: "Runbook for TravelAmuletDeadLetters"
order: 19
---

# Messages were set aside

**Alert:** `TravelAmuletDeadLetters`

**What it means.** Messages failed three times and wait in `wikivoyage.dead-letters`. The rest goes on. They are kept for 30 days.

**What the visitor sees.** These pages show their older text.

## First Checks

1. Which ones, and with what error?

   ```bash
   kubectl -n travelamulet exec deploy/pipeline-relay -- ./pipeline dead-letters
   ```

2. Is the page strange? Open it on Wikivoyage.

3. Do others fail in the same way?

   ```bash
   kubectl -n travelamulet logs -l app.kubernetes.io/name=embedding-worker --tail=50
   ```

## Likely Causes

- **A page that our code cannot handle.** The error names the step.
- So far only on purpose, with a trigger in the database that made one page fail.

## Undo

Fix the code, wait for the deploy, then send them again: `kubectl -n travelamulet exec deploy/pipeline-relay -- ./pipeline dead-letters --replay`.

## When To Do Nothing

Never quite. But one page can wait until tomorrow.
