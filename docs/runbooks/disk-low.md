---
title: "amulet's disk is nearly full"
description: "Runbook for TravelAmuletDiskLow"
order: 10
---

# amulet's disk is nearly full

**Alert:** `TravelAmuletDiskLow`

**What it means.** Under 10% of the disk is free, or Kubernetes reports disk pressure.

**What the visitor sees.** Nothing yet. When it is full, PostgreSQL stops writing and Kafka stops.

## First Checks

1. How full?

   ```bash
   ssh amulet df -h / /srv/data
   ```

2. Which volume?

   ```bash
   ssh amulet 'sudo du -xsh /srv/data/k3s/*'
   ```

3. How large are the database's tables?

   ```bash
   kubectl -n platform exec postgres-0 -- psql -U postgres -d travelamulet -c 'SELECT relname, pg_size_pretty(pg_total_relation_size(oid)) FROM pg_class WHERE relkind = $$r$$ ORDER BY pg_total_relation_size(oid) DESC LIMIT 8'
   ```

## Likely Causes

- Not seen so far. Kafka can take 3.7 GB at most by its topics' limits, but the volumes themselves enforce no size.
- **Old images.** Kubernetes deletes them by itself at 85%.
- **A second index version** that nobody removed after a comparison.

## Undo

Remove the retired index version ([Search data](../search-data.md)). Never delete files of PostgreSQL or Kafka by hand.

## When To Do Nothing

It is Kubernetes' own cleaning of images and the number is falling.
