---
title: "API requests fail"
description: "Runbook for TravelAmuletErrorBudgetBurn"
order: 1
---

# API requests fail

**Alert:** `TravelAmuletErrorBudgetBurn` with `slo=availability`

**What it means.** More than 1% of the API's requests may fail with a 5xx in 30 days, and now so many fail that the allowance is gone in days. Fast: over 14.4% in an hour. Slow: over 6% in six hours.

**What the visitor sees.** "Could not be loaded" on place pages, changes, or answers.

## First Checks

1. Which route fails? Dashboard TravelAmulet, "API requests per 5 minutes, by status", or, since the API started:

   ```promql
   sum by (http_route) (http_server_request_duration_seconds_count{service_name="travelamulet-api", http_response_status_code=~"5.."})
   ```

2. What does the API say?

   ```bash
   kubectl -n travelamulet logs -l app.kubernetes.io/name=api --tail=-1 --since=30m | grep -E '"level": ?"(WARN|ERROR)"' | tail -20
   ```

3. Is the database there, and does it still take connections?

   ```bash
   kubectl -n platform get pod postgres-0
   kubectl -n platform exec postgres-0 -- psql -U postgres -c 'SELECT usename, application_name, state, count(*) FROM pg_stat_activity GROUP BY 1, 2, 3 ORDER BY 4 DESC'
   ```

## Likely Causes

- **PostgreSQL has no connection left** (`SQLSTATE 53300`). Seen in the first load test, at 80 requests a second, when the AI service opened a new one for each climate and advisory. Since 24 December 2026 every process has [a share](../platform.md#connections), and an empty pool answers `503 server_busy`. So look for something that connects without a share.
- **PostgreSQL restarted.** See [the database restarted](database-restarted.md).
- **A new version is broken.** Compare the time of the first error with the last deploy.

## Undo

After a bad deploy, revert the commit on `main` and wait for Argo CD ([Undo](../platform.md#undo)).

## When To Do Nothing

The failures were a single burst during a deploy or a load test and the last 30 minutes are clean.
