---
title: "A part of the system does not run"
description: "Runbook for TravelAmuletWorkloadDown"
order: 16
---

# A part of the system does not run

**Alert:** `TravelAmuletWorkloadDown`

**What it means.** A Deployment or Rollout that should have a running copy has had none for 10 minutes.

**What the visitor sees.** See the table.

| Part | Without it |
| --- | --- |
| `api` | No data on any page |
| `ai` | No answers. Place pages open without climate and advisory |
| `web` | No website. It moves to the other node when the laptop is away |
| `pipeline-reader`, `-filter`, `-relay` | Edits wait. Nothing is lost for a day |
| `cloudflared`, `traefik`, `coredns` | Nobody gets in |
| `sealed-secrets-controller` | Changed secrets do not arrive. The present ones stay |
| `keda-operator` | The number of workers stays as it is |
| `argo-rollouts` | A new version of the API or the AI service waits. What runs stays |
| `argocd-*` | Merges do not arrive. Without `argocd-repo-server`, not even one that repairs it: apply `deploy/platform/argocd` by hand ([how](../platform.md#start-from-an-empty-cluster), step 3) |
| `otel-cluster` | [No news from the cluster](cluster-silent.md) |

## First Checks

1. Which one, and why?

   ```bash
   kubectl get deployments -A | awk '$3 ~ /^0/'
   kubectl -n travelamulet get rollouts            # the API and the AI service
   kubectl -n NAMESPACE describe pod -l app.kubernetes.io/name=NAME | tail -20
   ```

2. Is its node there?

   ```bash
   kubectl get nodes
   ```

3. What does it say?

   ```bash
   kubectl -n NAMESPACE logs -l app.kubernetes.io/name=NAME --tail=30
   ```

## Likely Causes

- **Its node is away.** Then nine parts are listed, but not `web` and `ai`, which move. See [a node is not ready](node-not-ready.md).
- **No room:** `Insufficient memory` in the events. Two copies of the AI service during a deploy are tight on `arch`.
- **The image cannot be pulled.** On `amulet` this was once the router's dead IPv6 resolvers.

## Undo

Revert the last change to it.

## When To Do Nothing

It is `sealed-secrets-controller` or `keda-*` and the laptop is just restarting. What runs keeps running without them.
