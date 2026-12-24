---
title: "The database is down"
description: "Runbook for TravelAmuletDatabaseDown"
order: 11
---

# The database is down

**Alert:** `TravelAmuletDatabaseDown`

**What it means.** PostgreSQL has not passed its readiness check for 2 minutes. There is one copy and no backup.

**What the visitor sees.** Place pages, changes, and answers "could not be loaded". The website itself opens.

## First Checks

1. What state is the pod in?

   ```bash
   kubectl -n platform get pod postgres-0
   kubectl -n platform describe pod postgres-0 | tail -25
   ```

2. What did it say last?

   ```bash
   kubectl -n platform logs postgres-0 --tail=40
   kubectl -n platform logs postgres-0 --previous --tail=40
   ```

3. Is there room?

   ```bash
   ssh amulet 'free -m; df -h /srv/data'
   ```

## Likely Causes

- **It was killed for memory** and is reading its log again. See [the database restarted](database-restarted.md).
- **A deploy of `deploy/platform/postgres`** restarts it. It takes seconds.
- **A setting that it refuses.** The log names it.

## Undo

Revert the last change in `deploy/platform/postgres`. **Never delete the volume or the claim:** there is no backup.

## When To Do Nothing

The log says it is recovering and counts forward.
