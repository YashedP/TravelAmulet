---
title: "Most answers are not re-ranked"
description: "Runbook for TravelAmuletRerankingSkipped"
order: 25
---

# Most answers are not re-ranked

**Alert:** `TravelAmuletRerankingSkipped`

**What it means.** For 15 minutes over half of the searches left out the re-ranking, because others were
waiting for it, or because it was not done 2.8 seconds after the search began. It runs one at a time and takes about a second of the laptop's processor.

**What the visitor sees.** Answers in time, with a slightly worse order: a good place is in the top ten for 86% of
the test questions and not 89%.

## First Checks

0. Which of the two? On the dashboard, or in Prometheus: `travelamulet_search_left_out_total{search_stage="rerank"}` by
   `search_left_out_reason`. `busy` is many questions at once, `slow` a slow machine or a slow word search before it.
1. Are there that many questions? The dashboard TravelAmulet has "Searches per 5 minutes, re-ranked or not".
   Above [about 50 a minute](../load-test.md#questions) this is expected.
2. Is the laptop busy with something else?

   ```bash
   kubectl top nodes
   kubectl top pods -A --sort-by=cpu | head -5
   ```

3. Does one visitor ask everything? The limit is ten questions in ten minutes for each address.

## Likely Causes

- **Many questions,** real or from a load test.
- **The embedding workers** run on the same processor. After a change of model they have hours of work.
- **The laptop is warm and slows down.**
- **The laptop is away.** Then the AI service runs on `amulet`, where re-ranking takes too long for most questions.

## Undo

Nothing to undo. A second copy of the AI service on the same laptop would not help.

## When To Do Nothing

Mostly. This is the service protecting its answers' time.
