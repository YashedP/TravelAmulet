---
title: "Runbooks"
description: "What to do for each alert"
order: 40
---

# Runbooks

One page for each alert. The rules are in the monitoring stack's own repository, and each alert links
here. All of them are quiet notices: none makes a sound, by day or by night.

[Launch day](launch-day.md) is not for an alert: it turns written answers on, and off.

**Before you type anything:**

```bash
export KUBECONFIG=~/.kube/travelamulet.yaml
```

- **Look, then change.** Every "first check" only reads.
- **Change through Git.** Argo CD puts a change by hand back within seconds.
- **The dashboard** TravelAmulet in Grafana shows most of what these pages ask for.
- `amulet` is the VM with the control plane, PostgreSQL, Kafka, and the API. `arch` is the laptop with
  the AI service, the website, and the workers. Without the laptop, the first two run on `amulet`.

| Page | Alert | Speaks when |
| --- | --- | --- |
| [API requests fail](slo-availability.md) | `ErrorBudgetBurn` | over 14.4% of requests fail for an hour, or 6% for six |
| [Answers are slow or fail](slo-answers.md) | `ErrorBudgetBurn` | over 72% of answers are late for an hour, or 30% for six |
| [Questions fail](questions-failed.md) | `QuestionsFail` | 3 questions in an hour failed or were partial, and over a tenth |
| [Edits become searchable too late](slo-freshness.md) | `ErrorBudgetBurn` | over 14.4% of edits are late for an hour, or 6% for six |
| [The pipeline is stuck](slo-pipeline.md) | `ErrorBudgetBurn` | the pipeline is unhealthy for 9 minutes of an hour, or 22 of six |
| [A public page does not answer](page-down.md) | `PageDown` | a page fails for 3 minutes |
| [A certificate ends soon](certificate-expiring.md) | `CertificateExpiring` | under 14 days are left |
| [The tunnel to Cloudflare is down](tunnel-down.md) | `TunnelDown` | no connection for 5 minutes |
| [A node is not ready](node-not-ready.md) | `NodeNotReady` | for 5 minutes, about 6 after it was lost |
| [No news from the cluster](cluster-silent.md) | `ClusterSilent` | nothing for 10 minutes |
| [amulet's disk is nearly full](disk-low.md) | `DiskLow` | under 10% free for 10 minutes |
| [The database is down](database-down.md) | `DatabaseDown` | not ready for 2 minutes |
| [The database restarted by itself](database-restarted.md) | `DatabaseRestarted` | at once |
| [Kafka is down](kafka-down.md) | `KafkaDown` | not ready for 5 minutes |
| [A container ran out of memory](out-of-memory.md) | `OutOfMemory` | at once |
| [A container keeps restarting](crash-loop.md) | `CrashLoop` | 3 restarts in 30 minutes |
| [A part of the system does not run](workload-down.md) | `WorkloadDown` | no copy for 10 minutes |
| [Nothing comes from Wikimedia](feed-silent.md) | `FeedSilent` | nothing for 20 minutes |
| [The feed has a hole](feed-missed.md) | `FeedMissed` | at once |
| [Messages were set aside](dead-letters.md) | `DeadLetters` | for 5 minutes |
| [Pages wait and no worker handles them](worker-stuck.md) | `WorkerStuck` | nothing done for 30 minutes |
| [The model's daily budget is nearly used](budget-nearly-used.md) | `BudgetNearlyUsed` | over $0.80 in 24 hours |
| [A deploy does not finish](deploy-stuck.md) | `DeployStuck` | for 30 minutes |
| [A release was taken back or stands still](release-stopped.md) | `ReleaseStopped` | for 10 minutes |
| [The database's connections are nearly used up](connections-nearly-used.md) | `ConnectionsNearlyUsed` | over 85% for 5 minutes |
| [Most answers are not re-ranked](reranking-skipped.md) | `RerankingSkipped` | over half for 15 minutes |

Changing the embedding model is planned work and has no alert: [its procedure](../model-switch.md#the-procedure).

The alerts' names all start with `TravelAmulet`, which the table leaves out.
