---
title: "The database's connections are nearly used up"
description: "Runbook for TravelAmuletConnectionsNearlyUsed"
order: 24
---

# The database's connections are nearly used up

**Alert:** `TravelAmuletConnectionsNearlyUsed`

**What it means.** Over 85% of the 47 connections have been in use for 5 minutes. Every process has a
[share](../platform.md#connections), so something runs twice, or something new connects.

**What the visitor sees.** Nothing yet. At 47, some requests get `503 server_busy`.

## First Checks

1. Who has them?

   ```bash
   kubectl -n platform exec postgres-0 -- psql -U postgres -c "SELECT usename, application_name, client_addr, state, count(*) FROM pg_stat_activity WHERE backend_type = 'client backend' GROUP BY 1, 2, 3, 4 ORDER BY 5 DESC"
   kubectl -n travelamulet get pods -o wide   # whose address is it?
   ```

2. Does one of them hold a transaction open?

   ```bash
   kubectl -n platform exec postgres-0 -- psql -U postgres -c "SELECT pid, now() - xact_start AS open, left(query, 60) FROM pg_stat_activity WHERE state = 'idle in transaction' ORDER BY 2 DESC LIMIT 5"
   ```

## Likely Causes

- **A release of both services and a deploy at the same time.** It ends by itself after some minutes.
- **A command by hand,** such as a load, during a release.
- **A new process without a row in the table.**

## Undo

Stop what is not needed. A single connection can be ended with `SELECT pg_terminate_backend(PID)`; its
pool opens another. Raising `max_connections` restarts the database and costs memory.

## When To Do Nothing

During a release, when it falls again.
