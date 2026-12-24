---
title: "The pipeline is stuck"
description: "Runbook for TravelAmuletErrorBudgetBurn"
order: 4
---

# The pipeline is stuck

**Alert:** `TravelAmuletErrorBudgetBurn` with `slo=pipeline`

**What it means.** 99% of minutes should be healthy: the newest event of the feed and the oldest unsent outbox message under 5 minutes old, under 10,000 raw events and under 100 changed pages waiting. No numbers at all counts as unhealthy.

**What the visitor sees.** Nothing at first. New edits stop appearing.

## First Checks

1. Which part?

   ```bash
   kubectl -n travelamulet get pods -l 'app.kubernetes.io/name in (pipeline-reader,pipeline-filter,pipeline-relay)'
   kubectl -n travelamulet exec deploy/pipeline-relay -- ./pipeline lag
   ```

2. What does it say?

   ```bash
   for part in reader filter relay; do kubectl -n travelamulet logs deploy/pipeline-$part --tail=5; done
   ```

3. Are Kafka and PostgreSQL ready?

   ```bash
   kubectl -n platform get pods kafka-0 postgres-0
   ```

## Likely Causes

- **Kafka or PostgreSQL is away.** Every part then waits and tries again for ever, at most a minute apart.
- **The relay is stopped.** It measures the lag for everyone, so without it there are no numbers.
- **Wikivoyage refuses us** (`429`, or `maxlag` while its own databases are behind). `pipeline-filter` waits as long as it says.
- **A deploy that crash-loops.** Once, new files arrived seven minutes before their images. Both come in one commit now.

## Undo

After a deploy: revert it. Otherwise the parts continue from where they were.

## When To Do Nothing

Less than an hour, and the lag is falling. Kafka keeps the raw events for a day.
