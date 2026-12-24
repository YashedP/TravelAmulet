---
title: "Edits become searchable too late"
description: "Runbook for TravelAmuletErrorBudgetBurn"
order: 3
---

# Edits become searchable too late

**Alert:** `TravelAmuletErrorBudgetBurn` with `slo=freshness`

**What it means.** 99% of Wikivoyage's edits should be searchable within 10 minutes. Usual is 7 seconds, and 16 for the slowest 5%.

**What the visitor sees.** Nothing at first sight. A place page or an answer shows yesterday's text, and "recent changes" runs behind.

## First Checks

1. Where do messages wait?

   ```bash
   kubectl -n travelamulet exec deploy/pipeline-relay -- ./pipeline lag
   ```

2. Which stage takes the time? Dashboard TravelAmulet, "Where that time goes": `read` is Wikimedia or our reader, `store` is Wikivoyage, `embed` is the outbox and the workers.

3. Do the workers work?

   ```bash
   kubectl -n travelamulet get scaledobject,pods -l app.kubernetes.io/name=embedding-worker
   kubectl -n travelamulet logs -l app.kubernetes.io/name=embedding-worker --tail=20
   ```

## Likely Causes

- **A large backfill is in front.** Edits share the topic with `pipeline reembed`.
- **PostgreSQL or Kafka was away.** The edits of that time all arrive late, once. Seen: 119 seconds after PostgreSQL was killed for memory.
- **The laptop was away,** so no worker could run.

## Undo

Nothing to undo: nothing is lost, only late. The pipeline goes on by itself.

## When To Do Nothing

The cause is over and the lag is falling. The late edits are counted when they arrive, so this speaks after the fact.
