---
title: "No news from the cluster"
description: "Runbook for TravelAmuletClusterSilent"
order: 9
---

# No news from the cluster

**Alert:** `TravelAmuletClusterSilent`

**What it means.** For 10 minutes the Collector `otel-cluster` has delivered nothing. The alerts about pods, deploys, and the tunnel cannot fire meanwhile. The page checks still can.

**What the visitor sees.** Nothing, when only the Collector is down. Everything is gone when it is `amulet`.

## First Checks

1. Does the cluster answer?

   ```bash
   kubectl get nodes
   ```

2. Does the Collector run, and can it deliver?

   ```bash
   kubectl -n platform get pods -l app.kubernetes.io/name=otel-cluster
   kubectl -n platform logs deploy/otel-cluster --tail=20
   ```

3. Is the VM up?

   ```bash
   ssh amulet uptime
   ```

## Likely Causes

- **The monitoring machine was away.** Then other projects have a gap as well.
- **`amulet` ran out of memory.** The k3s server itself grew to 1.2 GB before it got a target (`GOMEMLIMIT`). `ssh amulet free -m`.
- **The Collector passed its 150 MB.** `kubectl -n platform describe pod -l app.kubernetes.io/name=otel-cluster`.

## Undo

Revert the last change in `deploy/platform/telemetry`. Restarting the VM needs the owner's yes.

## When To Do Nothing

Both public pages answer and the monitoring machine was just restarted.
