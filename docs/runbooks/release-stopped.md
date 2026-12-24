---
title: "A release was taken back or stands still"
description: "Runbook for TravelAmuletReleaseStopped"
order: 23
---

# A release was taken back or stands still

**Alert:** `TravelAmuletReleaseStopped`

**What it means.** A new version of the API or the AI service was judged bad and lost its requests
(`Degraded`), or there was no verdict and it waits (`Paused`).

**What the visitor sees.** Nothing after `Degraded`: the old version answers everything. While `Paused`,
the new version still gets 10% or 50% of the requests.

## First Checks

1. Which one, and why?

   ```bash
   kubectl -n travelamulet get rollouts
   kubectl -n travelamulet get rollout NAME -o jsonpath='{.status.phase}: {.status.message}{"\n"}'
   ```

2. Which number was bad?

   ```bash
   kubectl -n travelamulet get analysisruns --sort-by=.metadata.creationTimestamp | tail -4
   kubectl -n travelamulet get analysisrun RUN -o json | jq -r '.status.metricResults[] | [.name, .phase, .message, (.measurements[-1].value // "")] | @tsv'
   ```

3. What did the new version say? Its pod is gone, but its log is in Grafana: `{service_name="travelamulet-ai"}`,
   with the pod's name in the field `pod`. The checks' own count is in `{service_namespace="travelamulet"} |= "sent"`.

## What To Do

- **The change is bad.** Revert it on `main`. The revert is a new version and is released like any other.
- **The version is good and the minute was bad,** such as a busy laptop or a restart. Try it again:

  ```bash
  kubectl -n travelamulet patch rollout NAME --subresource=status --type merge -p '{"status":{"abort":false}}'
  ```

- **`Paused`, because there were too few requests.** Look at the checks' Job and at Prometheus first. Then go on with

  ```bash
  kubectl -n travelamulet patch rollout NAME --subresource=status --type merge -p '{"status":{"pauseConditions":null,"controllerPause":false}}'
  ```

  or revert on `main`.

**Always, as the last step,** remove the date that Argo Rollouts leaves on the bad version:

```bash
kubectl -n travelamulet annotate rs -l app.kubernetes.io/name=NAME scale-down-deadline-
```

While it is there, the next release of this service has no time limit: a new version that never becomes ready is not
taken back after 5 minutes, but tried for ever. Visitors do not meet it, and [a crash loop](crash-loop.md) speaks after two minutes.
Seen in [a drill](../failure-drills.md#1-the-ai-service-dies) with Argo Rollouts 1.11.

## Likely Causes

- **Several numbers failed with "no such host" or a timeout:** Prometheus on the machine `monitor` was not
  reachable. A version that cannot be judged is not promoted.
- **Only `slow-answers`:** the new version is slower than the old one was in the same minutes. A busy laptop
  slows both, so that alone should not do it. With only 20 answers each, it still can.
- **`checks` failed and the others had no verdict:** the new pod did not answer at all.
- **The new pod was never ready:** see [a crash loop](crash-loop.md).

## When To Do Nothing

After `Degraded`, when a fix is on its way. The old version runs for as long as it has to.
