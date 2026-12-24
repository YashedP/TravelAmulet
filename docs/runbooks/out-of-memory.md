---
title: "A container ran out of memory"
description: "Runbook for TravelAmuletOutOfMemory"
order: 14
---

# A container ran out of memory

**Alert:** `TravelAmuletOutOfMemory`

**What it means.** A container passed its limit in the last 15 minutes. The kernel killed it and Kubernetes started it again. PostgreSQL has [its own page](database-restarted.md).

**What the visitor sees.** Depends on which one: `ai` answers, `web` the website, `api` everything. The pipeline's parts only cause a delay.

## First Checks

1. How close are the others?

   ```bash
   kubectl top pods -A --sort-by=memory | head -15
   ```

2. Did it grow slowly or at once? Dashboard TravelAmulet, "Machines".

3. What did it do last?

   ```bash
   kubectl -n NAMESPACE logs POD --previous --tail=30
   ```

## Likely Causes

- **A worker with a huge page.** It would be tried again for ever, and its partition stands still.
- **A slow leak.** The first run of 10,000 requests showed one in the worker. It is fixed.

## Undo

After a deploy: revert it. Otherwise raise the limit in `deploy/`, after a look at what the node has left.

## When To Do Nothing

It happened once, and memory is flat since.
