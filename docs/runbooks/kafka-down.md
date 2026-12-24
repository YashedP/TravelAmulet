---
title: "Kafka is down"
description: "Runbook for TravelAmuletKafkaDown"
order: 13
---

# Kafka is down

**Alert:** `TravelAmuletKafkaDown`

**What it means.** The only broker has not been ready for 5 minutes. A normal restart takes seconds.

**What the visitor sees.** Nothing at first. New edits stop appearing in search and in "recent changes".

## First Checks

1. What state is the pod in?

   ```bash
   kubectl -n platform get pod kafka-0
   kubectl -n platform describe pod kafka-0 | tail -25
   ```

2. What did it say?

   ```bash
   kubectl -n platform logs kafka-0 --tail=40
   ```

3. Is there room?

   ```bash
   ssh amulet 'free -m; df -h /srv/data'
   ```

## Likely Causes

- Killed on purpose it was back after 19 seconds, with nothing lost ([failure tests](../live-updates.md#failure-tests)). Away for 16 minutes, it lost nothing either, and the pipeline had caught up 30 seconds after it was back ([drill](../failure-drills.md#3-kafka-is-away)).
- **Its volume is full,** because a topic has no size limit.
- **Its own tools were run in the pod:** they start a second JVM in the same 900 MB. Use `./pipeline lag`.

## Undo

Revert the last change in `deploy/platform/kafka`. Do not delete its volume: what was not handled yet is only there.

## When To Do Nothing

Under an hour. The reader continues from its place, and Wikimedia remembers a week.
