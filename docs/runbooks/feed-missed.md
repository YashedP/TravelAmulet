---
title: "The feed has a hole"
description: "Runbook for TravelAmuletFeedMissed"
order: 18
---

# The feed has a hole

**Alert:** `TravelAmuletFeedMissed`

**What it means.** Wikimedia numbers its events without holes, and the reader saw one. An event of one of some thousand wikis is missing.

**What the visitor sees.** Almost surely nothing: Wikivoyage has 650 of about 3.5 million events a day.

## First Checks

1. When, and at a reconnect?

   ```bash
   kubectl -n travelamulet logs deploy/pipeline-reader --since=2h | grep -i -E 'missed|hole|reconnect|connect' | tail
   ```

2. Is an edit of Wikivoyage missing? Compare its own list of that hour with ours:

   ```bash
   curl -s 'https://en.wikivoyage.org/w/api.php?action=query&list=recentchanges&rcnamespace=0&rclimit=50&rctype=edit|new&rcprop=title|timestamp&format=json' | jq -r '.query.recentchanges[] | [.timestamp, .title] | @tsv'
   curl -s https://travelamulet-api.yashjani.com/v1/changes | jq -c '.' | head -c 2000
   ```

3. Is it getting more?

   ```promql
   sum(travelamulet_feed_missed_total)
   ```

## Likely Causes

- **A reconnect skipped an event** when two shared a millisecond. Seen at one of the first nine reconnects. The reader now asks for the five seconds before the last event, and the next 13 had no hole.
- **An outage longer than Wikimedia remembers,** a week at least.

## Undo

`pipeline catch-up` fetches what is missing from Wikivoyage's own lists, which go back 30 days ([Closing a gap](../live-updates.md#closing-a-gap)). For more, load a newer dump first. The next edit of that page also repairs it.

## When To Do Nothing

It is one event and no edit of Wikivoyage is missing.
