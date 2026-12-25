---
title: "The platform"
description: "The Kubernetes cluster around the two services"
order: 33
---

# The platform

Two k3s nodes run everything. Argo CD keeps them equal to the `deploy/` folder
in Git; nobody deploys by hand. The API and the AI service come from the branch `deployed`,
everything else from `main`.

| Node | Label `travelamulet.dev/role` | What goes there |
| --- | --- | --- |
| `amulet`, a virtual machine | `stateful` | The control plane, everything with data, and the way in |
| `arch`, a laptop on Wi-Fi | `stateless` | What can stop and start again anywhere |

The nodes talk over a private encrypted network. No port is open to the internet.

## Layout

| Path | Argo CD Application | What it is | Node |
| --- | --- | --- | --- |
| `deploy/argocd` | `root` | One Application per row below, and the `platform` namespace | |
| `deploy/platform/k3s` | `k3s` | Settings for the DNS server and the ingress (Traefik) that k3s installs | `amulet` |
| `deploy/platform/argocd` | `argocd` | Argo CD itself, without Dex, notifications, and ApplicationSets | `arch` |
| `deploy/platform/sealed-secrets` | `sealed-secrets` | Turns the encrypted secrets in this repository into Kubernetes Secrets | `arch` |
| `deploy/platform/postgres` | `postgres` | PostgreSQL 19 with pgvector, one copy, 20 GB volume | `amulet` |
| `deploy/platform/kafka` | `kafka` | [Kafka](live-updates.md#kafka), one broker, 8 GB volume | `amulet` |
| `deploy/platform/keda` | `keda` | KEDA, which runs the [embedding workers](live-updates.md) only while there is work | `arch` |
| `deploy/platform/argo-rollouts` | `argo-rollouts` | Argo Rollouts, which [releases](releases.md) the API and the AI service gradually | `arch` |
| `deploy/platform/telemetry` | `telemetry` | An OpenTelemetry Collector per node, and one for the state of the cluster | both |
| `deploy/overlays/home` | `travelamulet` | The API, the AI service, the ingress rule | both. The AI service moves to `amulet` when the laptop is away |
| `deploy` in [TravelAmulet-Frontend](https://github.com/YashedP/TravelAmulet-Frontend) | `website` | The website and its ingress rule. Its own workflow writes its image tag there | `arch`, or `amulet` when the laptop is away |
| `deploy/platform/cloudflared` | `cloudflared` | The Cloudflare Tunnel | `amulet` |

The rows are in the order in which an empty cluster starts them (the
`sync-wave` annotations): DNS, then secrets, then the database, Kafka, KEDA, Argo Rollouts, and telemetry,
then the services, and the public door last.

## From A Merge To The Cluster

1. A merge changes `main`. Argo CD reads the repository about once a minute and
   applies what changed under `deploy/`. A file removed from Git is removed from
   the cluster.
2. The API and the AI service (`deploy/overlays/home`) take the way through the branch
   `deployed`: GitHub Actions tests the commit, builds its images, and only then writes files and
   image tags there. A new version of either is then [released gradually](releases.md). See [Deployment](guides/deployment.md#from-a-merge-to-the-cluster).
3. A change made with `kubectl` to something in Git is put back within seconds.

```bash
kubectl -n argocd get applications                        # Synced and Healthy?
kubectl -n argocd port-forward svc/argocd-server 8443:443 # the web page: https://localhost:8443
```

The web page's user is `admin`. The first password is in the Secret
`argocd-initial-admin-secret`.

A sync that fails is tried ten times. `retry.refresh` makes each try use the newest commit. Without it,
on 24 December 2026, Argo CD kept repeating an old commit for over an hour while the fix was on `main`.

To check Git now instead of within a minute:

```bash
kubectl -n argocd annotate application travelamulet argocd.argoproj.io/refresh=normal
```

## Undo

Revert the commit on `main`. The platform's parts are back within a minute, and the API and the
AI service after CI and new images, about seven minutes.

When that is too slow for the API and the AI service, undo the last commit of `deployed`, which
holds their files and image tags. The old images still exist. Going back is a [release](releases.md) too, so it
takes about seven minutes; a bad version that is still being released is taken back faster by itself. Then
revert on `main` as well, because the next merge writes `deployed` again.

```bash
git fetch origin deployed && git worktree add --detach /tmp/undo origin/deployed
git -C /tmp/undo revert --no-edit HEAD && git -C /tmp/undo push origin HEAD:deployed
git worktree remove /tmp/undo
```

- **Do not use Argo CD's own rollback:** automatic sync is on, so it would move forward again.
- **The database is not covered.** A migration that ran stays, and there is no backup of the data yet.
- **To hold one Application still** while you look at a problem, stop `root` first, because it would turn the setting back on:

  ```bash
  kubectl -n argocd patch application root travelamulet --type merge -p '{"spec":{"syncPolicy":{"automated":null}}}'
  # afterwards
  kubectl apply --server-side --force-conflicts -f deploy/argocd/root.yaml -f deploy/argocd/travelamulet.yaml
  ```

## Add Or Change A Secret

Secrets are in Git, encrypted. Only the controller's private key in the cluster
opens them. Each one is bound to its name and namespace.

```bash
# A new secret. The value comes from a prompt, so it is not in the shell history.
read -rs VALUE
printf %s "$VALUE" | kubectl create secret generic NAME --namespace NAMESPACE \
  --dry-run=client -o yaml --from-file=KEY=/dev/stdin \
  | kubeseal --controller-namespace kube-system --format yaml > deploy/.../NAME.sealed.yaml

# One more key, or a new value for a key, in an existing file.
printf %s "$VALUE" | kubectl create secret generic api-secrets --namespace travelamulet \
  --dry-run=client -o yaml --from-file=RESEND_API_KEY=/dev/stdin \
  | kubeseal --controller-namespace kube-system --format yaml \
      --merge-into deploy/overlays/home/api-secrets.sealed.yaml
```

Add a new file to `resources` in the folder's `kustomization.yaml` and merge.
A pod reads a Secret only when it starts, so after a changed value restart it:
`kubectl -n travelamulet delete pod -l app.kubernetes.io/name=api`. That is a few seconds without the API.

| Secret | Namespace | Keys |
| --- | --- | --- |
| `api-secrets` | `travelamulet` | Listed in [Deployment](guides/deployment.md#what-the-api-needs-to-start) |
| `postgres-credentials` | `platform` | `superuser-password`, `app-password`, `monitor-password` |
| `cloudflared-token` | `platform` | `token` |
| `release-prometheus` | `travelamulet` | `address`: where a release asks for its numbers. A private address too |
| `otel-gateway` | `platform` | `endpoint`: `host:port` of the monitoring stack. Not a password, but a private address |

The database's password is in two places. To change it, change the role's
password in PostgreSQL, then `app-password` and `DB_CONNECTION`. The
first two values of `postgres-credentials` are read only when the volume is empty; the Job `postgres-roles` sets
`monitor-password` after each sync.

### The Private Key

Whoever has the key can read every secret in this repository, old commits
included. Without it, every secret has to be made again.

It is backed up on the owner's Mac, outside every repository, as
`~/.kube/travelamulet-sealed-secrets-key.yaml` (mode 600). Automatic key renewal
is off, so this one backup stays complete. Make it again only after adding a key
by hand:

```bash
(umask 077; kubectl -n kube-system get secret \
  -l sealedsecrets.bitnami.com/sealed-secrets-key -o yaml \
  > ~/.kube/travelamulet-sealed-secrets-key.yaml)
```

To restore it in a cluster:

```bash
kubectl apply -f ~/.kube/travelamulet-sealed-secrets-key.yaml
kubectl -n kube-system rollout restart deployment sealed-secrets-controller   # if it is already running
```

## Start From An Empty Cluster

You need two k3s nodes with the labels above, installed with
`--disable servicelb`, and the key backup.

```bash
export KUBECONFIG=~/.kube/travelamulet.yaml

# 1. DNS and the ingress. The next steps download from GitHub.
kubectl apply --server-side --force-conflicts -k deploy/platform/k3s

# 2. The old private key first, so the controller does not make a new one.
kubectl apply -f ~/.kube/travelamulet-sealed-secrets-key.yaml

# 3. Argo CD.
kubectl apply --server-side -f deploy/platform/argocd/namespace.yaml
kubectl apply --server-side --force-conflicts -k deploy/platform/argocd
kubectl -n argocd rollout status statefulset/argocd-application-controller
kubectl -n argocd rollout status deployment/argocd-repo-server

# 4. Everything else.
kubectl apply --server-side -f deploy/argocd/root.yaml
kubectl -n argocd get applications --watch
```

The database starts empty: PostgreSQL creates the user, the database, and the
`vector` extension on its first start, and the API creates its tables.

The tunnel, its public host name, and the forward to
`http://traefik.kube-system.svc.cluster.local:80` are set in Cloudflare, not here.

## Limits In The Database

On 23 December 2026 a query typed by hand joined every passage into one text. PostgreSQL passed its
limit of 1 GiB, and the kernel ended the server with everything in it. Now such a query fails alone.

**For anything typed by hand, use the role `travelamulet_reader`.** It can read every table and write
nothing:

```bash
kubectl -n platform exec -it postgres-0 -- psql -U travelamulet_reader travelamulet
```

It has no password, so it works only from inside the pod, which is where `kubectl exec` and
`kubectl port-forward` arrive.

| Limit | `travelamulet`, the services | `travelamulet_reader`, by hand | Without it |
| --- | --- | --- | --- |
| Memory of one server process | 384 MiB, for every role and the superuser | the same | The query above ends the server |
| `statement_timeout` | 60 s | 15 s | A forgotten join keeps a core busy for hours |
| `idle_in_transaction_session_timeout` | 60 s | 30 s | A forgotten `BEGIN` keeps locks, and old rows pile up |
| `work_mem`, `hash_mem_multiplier` | 8 MB, 1 | 4 MB, 1 | Each sort and hash of each connection may take more |
| `temp_file_limit` | 1 GB | 256 MB | A large sort fills the disk that Kafka shares |
| `lock_timeout`, connections | none | 2 s, 3 | A question by hand holds up the services |

- **The memory limit does the main work.** It is `ulimit -d` in `postgres.yaml`, which counts what a
  process has for itself and not the shared buffers. `work_mem` would not have helped: it does not
  count what `string_agg` and `array_agg` collect. The same query was tried in a container with these files,
  as all three roles: "out of memory" after 0.3 seconds, and no restart.
- **It holds for one process at a time.** Several such queries at the same moment can still pass the container's 2.25 GiB.
- **The roles' limits are in `deploy/platform/postgres/roles.sql`.** The Job `postgres-roles` runs it
  after each sync, so an existing and a rebuilt database get the same. Is it done?
  `kubectl -n platform get job postgres-roles`. **Argo CD can show `Synced` and `Healthy` while this Job
  fails,** because neither word covers hooks. `kubectl -n argocd get application postgres -o
  jsonpath='{.status.operationState.phase}'` does.
- **A job that needs longer says so itself:** the commands for loading and embedding do, and
  [migrations](guides/postgresql.md) have to.
- **The container may use 2.25 GiB,** since 25 December 2026, 00:46 UTC. The kernel counts files that were read against the limit too, and searches read
  about 1.8 GB of tables and indexes. With 1.5 GiB, 600 MB were left for them beside the shared buffers, and now it is 900.
  **That changed nothing that can be measured:** a search still reads about 3,800 pages of 4 KB again that had been in memory before. `amulet` itself has
  no more room, and the system takes such pages first. What would help is more memory for the VM, or fewer pages for each search. The higher
  limit takes nothing from others, so it stays.
- **After a restart PostgreSQL reads its shared buffers again** (`pg_prewarm`, in `shared_preload_libraries`). Every five minutes it writes down which
  pages it holds. Without that, the first searches read the vector index from the disk. It was tried in a container, where 263 MB were back within three seconds,
  and not yet on the cluster: the restart that turned it on had no list to read.
- **768 MB are PostgreSQL's own shared buffers,** since 24 December 2026, 16:49 UTC. The container had 1.5 GiB from then on. Before, it
  had 1 GiB and 384 MB, and one vector index has 465 MB. Everything measured before that, such as the
  [change of the embedding model](model-switch.md) an hour earlier, ran with the old values. Measured that day, three runs of the 100 development questions each, one question at
  a time:

  | Shared buffers | Vector search, half and 95% within | Word search | The whole search with re-ranking | Read from outside them |
  | --- | --- | --- | --- | --- |
  | 384 MB | 171 to 186 ms, 306 to 331 ms | 226 to 257 ms, 541 to 598 ms | 1.24 to 1.26 s, 1.64 to 1.65 s | 22% |
  | **768 MB** | 91 to 115 ms, 165 to 278 ms | 173 to 192 ms, 456 to 507 ms | 1.20 to 1.21 s, 1.52 to 1.57 s | 7% |

  Both searches are clearly faster. A visitor gains 4%, which is little but more than the runs differ among themselves, because [re-ranking](search-quality.md#time) takes most of the time.
  It costs 400 MB: 1.8 GB stayed available on `amulet`, and 1.2 GB with
  [everything on it that a visitor needs](failure-drills.md#5-the-laptop-goes-away). That is why it is not more.

## Connections

PostgreSQL allows 50 connections, and keeps 3 of them for its superuser. Everything else has to share
47, also in the worst minute, when old and new versions run side by side:

| Process | Each | Most at once | Connections |
| --- | --- | --- | --- |
| API | 7 | 2, during a release | 14 |
| AI service: search | 6 | 2, during a release | 12 |
| AI service: climates, advisories, daily limits | 2 | 2, during a release | 4 |
| `pipeline-reader`, `-filter`, `-relay` | 2 | 1 of each: the old one stops first | 6 |
| `embedding-worker`: pages, and counting deliveries | 2 | 2: a deploy stops one before it starts one | 4 |
| `advisory-refresh`, every six hours | 1 | 1 | 1 |
| `travelamulet_reader`, by hand | | 3, a limit of the role | 3 |
| Numbers for the monitoring | | 2, a limit of the role | 2 |
| **Together** | | | **46 of 47** |

The one left over is for a command such as a load, which can also use what a quiet cluster leaves free. The job that sets the roles uses the superuser's.

- **When a pool is empty,** a request waits: one second in the API, half a second for a climate or an
  advisory, two seconds for a search. Then the answer is 503 with `Retry-After`, and not a 500.
- **In the AI service every connection comes from `ai/src/travelamulet_ai/database.py`.** Climates and
  advisories once opened their own, and at 80 page reads a second they took the API's.
  A test fails when code opens one beside the pools.
- **Seven are enough for the API,** because most queries take a few milliseconds. The [load
  test](load-test.md#reads) shows how far they go.
- **Anything new that connects** needs a row here first.

## The Visitor's Address

Rate limits count requests per visitor, so the API must know the real address
and must not believe an invented one. A request passes four parties:

| Step | What happens to the address |
| --- | --- |
| Cloudflare | Sets `CF-Connecting-IP` to the visitor's address. A request that brings its own `CF-Connecting-IP` is refused with 403, and a visitor's `CF-Connecting-IPv6` is removed |
| `cloudflared` | Passes the request on unchanged. Its connection to Cloudflare is outgoing and authenticated by the tunnel's token |
| Traefik | Keeps `X-Forwarded-*` only when the sender is in the pod network. Passes `CF-Connecting-IP` on without checking it |
| API | Reads `CF-Connecting-IP` (`CLIENT_IP_HEADER_STRATEGY=cloudflare`), but only when the sender is in the pod network (`TRUSTED_PROXY_CIDRS`) |

Neither Traefik nor the API can check the header, so what makes it true is that
nobody else can reach them:

- Traefik accepts connections only from the `cloudflared` pod and the API, and the API only from Traefik and the checks of a release (NetworkPolicies).
- Traefik's Service is a `ClusterIP`. A `NodePort` or `LoadBalancer` would open a port on every node, and requests through it can look as if they came from the pod network.

`10.42.0.0/16` is k3s's default pod network. A cluster with another range needs
the change in `deploy/platform/k3s/traefik.yaml` and `deploy/overlays/home`.

## Telemetry

One Collector per node, as a DaemonSet: logs and per-pod numbers can only be
read on their own node, and an app then also has a receiver beside it. Apps send
to `http://otel-agent.platform:4318`, which always leads to the agent on their
own node.

| Signal | Find it by |
| --- | --- |
| Logs (Loki) | `{service_name="travelamulet-api"}`, `{service_namespace="platform"}`; `pod` is a field of each line, not a label |
| Traces (Tempo) | `{resource.service.name="travelamulet-ai"}` |
| App metrics (Prometheus) | `http_server_request_duration_seconds_count{service_name="travelamulet-api"}` |
| State of the cluster (Prometheus) | `{service_name="k8s-cluster"}`: `k8s_node_condition_ready`, `k8s_container_restarts` (its label `last_end` says `OOMKilled` after a memory kill), `k8s_deployment_available`, `k8s_statefulset_ready_pods`; also `argocd_app_info` and `cloudflared_tunnel_ha_connections` |
| PostgreSQL (Prometheus) | `{service_name="postgres"}`: `travelamulet_postgres_connections` by state and `_connections_limit`, `_transactions_total`, `_blocks_total` (from memory or outside), `_deadlocks_total`, `_temp_files_total`, `_temp_bytes_total`, `_size_bytes` |
| Pod metrics (Prometheus) | `k8s_pod_memory_working_set_bytes{k8s_namespace_name="travelamulet"}`; also `k8s_container_*` and `k8s_node_*`. `amulet`'s data disk is `k8s_volume_available_bytes{k8s_pod_name="postgres-0"}`; `k8s_node_filesystem_*` is its system disk |

- `host` is the node. `service_namespace` is the Kubernetes namespace.
- Each agent keeps its place in the logs and its unsent data in `/var/lib/travelamulet-otel-agent` on the node, so a restart loses nothing.
- **One more Collector, `otel-cluster`,** asks the control plane how things are, and reads the numbers of Argo CD, `cloudflared`, and PostgreSQL. It runs once, beside the control plane, because an agent on a node that is gone says nothing. It cannot read Secrets from the control plane.
- **PostgreSQL's numbers need no exporter.** The Collector asks two short queries every 30 seconds over
  one connection, as the role `travelamulet_monitor`, which sees statistics and no table. On a Mac,
  the usual exporter took 7 MiB in a pod of its own, and this nothing that could be measured (38 MiB with it and 40 without).
- The agents do not send their own logs: `kubectl -n platform logs daemonset/otel-agent`.

## Memory

Measured on 2026-12-23 with `kubectl top`, an hour after the cluster was made,
with no traffic. MiB, beside the plan's budget. `kubectl top` counts recently
used file cache too, which the system can take back.

| Node | Part | Used now | Highest seen | Limit | Budget |
| --- | --- | --- | --- | --- | --- |
| `amulet` | k3s server, containerd, and the operating system | 1,761 | | none | 900, with the four rows below |
| | Traefik | 31 | 31 | 150 | |
| | CoreDNS | 19 | 20 | 170 | |
| | metrics-server | 25 | 26 | none | |
| | local-path-provisioner | 14 | 15 | none | |
| | PostgreSQL, empty | 40 | 46 | 1,024 | 1,000 |
| | API | 8 | 17 | 150 | 350, with the two rows below |
| | Telemetry agent | 80 | 80 | 150 | |
| | `cloudflared` | 21 | 22 | 100 | |
| | **Whole node** | **1,999** | | | **about 3,200, with Kafka (900)** |
| `arch` | k3s agent and containerd | 254 | | none | 300 |
| | Argo CD, four pods | 328 | 565 | 1,080 | 800, with Argo Rollouts and KEDA |
| | Sealed Secrets | 34 | 35 | 100 | |
| | Telemetry agent | 85 | 90 | 150 | 350, with an API copy and a cache |
| | AI service, one copy | 47 | 50 | 400 | 1,400 for two copies with models |
| | **All of the cluster's part** | **748** | | | **3,500 to 4,100** |

Kafka, the live updates, and KEDA came later: [their memory](live-updates.md#measured). PostgreSQL's limit is
[2.25 GiB now](#limits-in-the-database), and the k3s server's target [was raised](#the-control-planes-memory). The rest of this section is
as it was on that first day.

**The platform alone is not under the 2,200 MB gate.** Without the API and the
AI service it uses about 2,690 MiB: 1,990 on `amulet` and 700 on `arch`.

- **The k3s server is the reason.** Its own process holds about 1,170 MiB. The whole control plane was budgeted at 900.
- **Counting only memory the system cannot take back,** the total is about 1,900 MiB.
- **`amulet` is the node to watch.** About 1,900 MiB was free there. Kafka (900) and a full PostgreSQL (about 960 more) would have used nearly all of it.
  A day later, with all of it running and what moves over from a lost laptop, [1.2 GB were left](failure-drills.md#what-was-changed).

### The Control Plane's Memory

The k3s server aims for at most 1000 MiB of Go memory (`GOMEMLIMIT`), and until 24 December 2026 it was 700. That is a wish and
not a limit: when the live data comes close, Go collects garbage all the time. On that day, from 04:28 to
05:14 and again from 05:57 to 06:08, it used over 1.7 of `amulet`'s 2 cores for that, and many answers took 5 seconds or
failed. Two things had come together within a minute:

- **Argo Rollouts was installed.** Each kind of a cluster comes with a schema, and the server keeps all
  of them in memory. The largest are now replaced by empty ones, in `deploy/platform/argo-rollouts`, `argocd`,
  `keda`, and `k3s`. That freed about 60 MB.
- **A load test's port-forward broke** when a deploy replaced its pod. After that the server had about 9,000
  goroutines, which is probably what it left behind.

**Solved later that day,** on the machine and not in this repository: the target was raised to 1000 MiB, and k3s was restarted
once. After that the server held about 740 MB and used 10 to 20% of a core. Until then the smaller schemas had only contained it, with
about 10 MB of room. Both changes came together, so which of them did more is not known.

**If it comes back,** raise the target. Do not lower it.

How to see it: `kubectl top node amulet` near 2,000m while no pod is busy, and

```bash
kubectl get --raw /metrics | grep -E '^go_gc_heap_(live|goal)_bytes'   # equal: no room is left
```

## Rules That Were Learned The Hard Way

- **Never create a Service of type `LoadBalancer`, and never use a `hostPort` of 80 or 443.** The laptop serves other sites on those ports.
- **Outside names are answered by a public resolver**, set in `deploy/platform/k3s/coredns.yaml`. The home router's replies for names it has cached are refused by Go programs, and `cloudflared` then finds no address to connect to.
- **The tunnel uses HTTP/2 and IPv4.** Packets in the pod network are at most 1230 bytes, too small for QUIC's first packets, and pods have no IPv6.
- **k3s writes its own Traefik settings again whenever it restarts**, from a file on `amulet`. Argo CD puts ours back within minutes, and Traefik restarts twice.
