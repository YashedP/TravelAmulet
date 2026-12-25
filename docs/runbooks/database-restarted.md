---
title: "The database restarted by itself"
description: "Runbook for TravelAmuletDatabaseRestarted"
order: 12
---

# The database restarted by itself

**Alert:** `TravelAmuletDatabaseRestarted`

**What it means.** The PostgreSQL container ended and Kubernetes started it again within the last 15 minutes. A deploy does not raise this.

**What the visitor sees.** 2 to 4 seconds of errors, and a few slower answers: up to about 3 seconds for the first ones. PostgreSQL reads [what it had in memory](../platform.md#limits-in-the-database) again by itself. An edit of that moment is searchable some seconds later than usual.

## First Checks

1. Why did it end? `OOMKilled` means memory:

   ```bash
   kubectl -n platform get pod postgres-0 -o jsonpath='{.status.containerStatuses[0].lastState.terminated}{"\n"}'
   ```

2. What ran just before?

   ```bash
   kubectl -n platform logs postgres-0 --previous --tail=40
   ```

3. Is it well now?

   ```bash
   kubectl -n travelamulet exec deploy/pipeline-relay -- ./pipeline lag
   ```

## Likely Causes

- **A query typed by hand** that joined every passage into one text took all of its memory, then 1 GiB. Seen on 23 December 2026. The kernel killed it, and it accepted connections again after a second. Since then each server process has a limit of its own, so such a query should fail alone.
- **The vector index and a large sort at once.** The index alone holds most of the shared memory.

## Undo

Stop the query or the job that caused it. For questions typed by hand, use the role `travelamulet_reader`, which only reads and has limits ([The platform](../platform.md)).

## When To Do Nothing

It was one restart, the cause is known, and the lag is back at zero.
