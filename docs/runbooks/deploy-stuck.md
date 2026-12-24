---
title: "A deploy does not finish"
description: "Runbook for TravelAmuletDeployStuck"
order: 22
---

# A deploy does not finish

**Alert:** `TravelAmuletDeployStuck`

**What it means.** An Argo CD Application has been out of sync with Git or unhealthy for 30 minutes.

**What the visitor sees.** Usually nothing: the old version runs on.

## First Checks

1. Which one, and why?

   ```bash
   kubectl -n argocd get applications
   kubectl -n argocd get application NAME -o jsonpath='{.status.conditions}{"\n"}{.status.operationState.message}{"\n"}'
   ```

2. Which of its parts?

   ```bash
   kubectl -n argocd get application NAME -o json | jq -r '.status.resources[] | select(.status != "Synced" or (.health.status // "Healthy") != "Healthy") | [.kind, .name, .status, .health.status] | @tsv'
   ```

3. Did the workflow that builds the images pass?

   ```bash
   gh run list --repo YashedP/TravelAmulet --limit 5
   ```

## Likely Causes

- **`travelamulet` is Synced and Degraded:** a [release was taken back](release-stopped.md).
- **A new pod does not become ready.** See [a crash loop](crash-loop.md).
- **Someone changes a field that Git also sets.** KEDA does this with `replicas`, so the worker's file has none.
- **Argo CD cannot read GitHub.** All Applications then say `Unknown`.

## Undo

Revert the commit on `main`. Argo CD's own rollback does not hold, because automatic sync is on.

## When To Do Nothing

An Application is held still on purpose while someone looks at a problem.
