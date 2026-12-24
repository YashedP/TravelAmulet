---
title: "A container keeps restarting"
description: "Runbook for TravelAmuletCrashLoop"
order: 15
---

# A container keeps restarting

**Alert:** `TravelAmuletCrashLoop`

**What it means.** The same container ended and started at least three times in 30 minutes.

**What the visitor sees.** After a deploy often nothing, because the old copy stays until the new one is ready. That is not so for the pipeline's parts and the worker, which stop first. When the only copy crashes: see [the table](workload-down.md).

## First Checks

1. Which one, and how does it end?

   ```bash
   kubectl get pods -A | grep -v -E 'Running|Completed'
   kubectl -n NAMESPACE describe pod POD | sed -n '/Last State/,/Ready/p'
   ```

2. What does it say before it ends?

   ```bash
   kubectl -n NAMESPACE logs POD --previous --tail=30
   ```

3. What changed?

   ```bash
   kubectl -n argocd get applications
   git log --oneline -5 origin/main
   ```

## Likely Causes

- **New files with an old image.** The Kubernetes files arrived seven minutes before the images, and a new process started from an image that did not know its command. Files and images now arrive in one commit on the branch `deployed`.
- **The API before its database.** It ends when it cannot reach it. An init container waits for the port now.
- **A setting that is missing.** The API's last line names it.

## Undo

Revert the commit on `main`.

**The cause is gone and it still does not run?** Kubernetes waits longer before each start, up to 5 minutes. A new pod starts at once:

```bash
kubectl -n NAMESPACE delete pod POD
```

## When To Do Nothing

It runs now, and the restarts were all in the first two minutes of a deploy.
