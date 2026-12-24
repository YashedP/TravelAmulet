---
title: "Pages wait and no worker handles them"
description: "Runbook for TravelAmuletWorkerStuck"
order: 20
---

# Pages wait and no worker handles them

**Alert:** `TravelAmuletWorkerStuck`

**What it means.** Pages have been waiting for over 30 minutes and none was finished.

**What the visitor sees.** New edits are in "recent changes", but not in search.

## First Checks

1. Is there a worker?

   ```bash
   kubectl -n travelamulet get scaledobject embedding-worker
   kubectl -n travelamulet get pods -l app.kubernetes.io/name=embedding-worker
   ```

2. What does it say?

   ```bash
   kubectl -n travelamulet logs -l app.kubernetes.io/name=embedding-worker --tail=30
   ```

3. Does KEDA see the lag?

   ```bash
   kubectl -n keda logs deploy/keda-operator --tail=20
   ```

## Likely Causes

- **Someone paused it** and forgot: the annotation `autoscaling.keda.sh/paused-replicas`.
- **The laptop is away,** or has no memory for a worker.
- **One page kills the worker again and again.** Then [out of memory](out-of-memory.md) or [a crash loop](crash-loop.md) speaks too.

## Undo

Take the pause off: `kubectl -n travelamulet annotate scaledobject embedding-worker autoscaling.keda.sh/paused-replicas-`.

## When To Do Nothing

You paused it yourself.
