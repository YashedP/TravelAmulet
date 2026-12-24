---
title: "Nothing comes from Wikimedia"
description: "Runbook for TravelAmuletFeedSilent"
order: 17
---

# Nothing comes from Wikimedia

**Alert:** `TravelAmuletFeedSilent`

**What it means.** The newest event of the edit stream has been over 5 minutes old, or the reader has reported nothing, for 15 minutes. So the feed stopped about 20 minutes ago. [The pipeline is stuck](slo-pipeline.md) usually speaks before this.

**What the visitor sees.** Nothing at first. New edits do not appear.

## First Checks

1. What does the reader say?

   ```bash
   kubectl -n travelamulet logs deploy/pipeline-reader --tail=20
   ```

2. Does the feed work at all?

   ```bash
   curl -sN -m 5 -A 'travelamulet-check' https://stream.wikimedia.org/v2/stream/recentchange | head -c 300
   ```

3. Is Kafka ready? The reader stops reading when it cannot store.

   ```bash
   kubectl -n platform get pod kafka-0
   ```

## Likely Causes

- **Wikimedia has an incident.** The reader waits longer each time, up to two minutes.
- **`429` or `403`.** It waits as long as it is told, or five minutes. Check that only one reader runs.
- **It cannot save its place,** because PostgreSQL is away.

## Undo

Nothing to undo. It continues from the saved place, for at least a week. After the cause is gone it can take 2 more minutes until it tries again, and then under a minute to catch up on 20.

## When To Do Nothing

Wikimedia has an incident (https://www.wikimediastatus.net). Do not restart the reader: each start is another connection for them.
