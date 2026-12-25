---
title: "Deployment"
description: "Deploy the backend API service"
order: 31
---

# Deployment

TravelAmulet runs on a small Kubernetes cluster. This page covers the two
services in this repository. The database, the tunnel, Argo CD, and the other
things around them are in [The platform](../platform.md).

## Routing Model

Use a clear split between frontend pages and backend-owned traffic. Browser
users should land on the frontend. OAuth callbacks and API requests
should reach the backend; credential emails use codes submitted by the
frontend rather than backend verification links.

## Production Readiness

Before production, configure real database, email, OAuth, cookie,
CORS, access-token signing key, and secret values. Every instance must use the
same `ACCESS_TOKEN_SIGNING_KEY`; see [Configuration](../configuration.md) for
generation and rotation.

Instances sharing a database must keep their clocks synchronised (NTP) to well
within the 30-second refresh grace window, because refresh-token classification
compares timestamps written by different instances.

`cmd/server` blank-imports `time/tzdata`, so `time.LoadLocation` works with IANA
names such as `America/New_York` although the image has no zone files. Another
binary that loads named zones needs the same import.

## From A Merge To The Cluster

1. A merge to `main` runs `ci.yml`.
2. When it passes, `images.yml` builds both images for `linux/amd64` and pushes
   them to GHCR, tagged with the full commit SHA.
3. The same workflow then runs `scripts/publish-deploy.sh`: it copies `deploy/` of that
   commit to the branch `deployed`, with the SHA as the tag of each image that changed, in one commit.
4. Argo CD applies `deploy/overlays/home` of the branch `deployed` to the cluster.
5. Argo Rollouts gives the new version a tenth of the requests, judges it, and promotes it or takes
   it back: [Releases](../releases.md).

**Why a branch of its own.** Argo CD used to follow `main`, where a merge's files arrived about
seven minutes before its images. A new process then started from an old image that did not know its
command, and crashed until the images came. Now files and images arrive in one commit. Tried on 24
December 2026 with a process that no earlier image knew: it started once and ran, 8 minutes after
the merge.

- **Never commit to `deployed` by hand**, except to [undo](../platform.md#undo) something quickly.
  The next merge to `main` replaces everything in it.
- **A change to `deploy/overlays/home` or `deploy/base` also waits** for CI and the images, about
  seven minutes. The other folders in `deploy/` reach the cluster within a minute, from `main`,
  because their images are not built here.
- **The tags in `main` mean nothing** and stay zeros.

| Service | Image | Port | Liveness | Readiness |
| --- | --- | --- | --- | --- |
| `api` | `ghcr.io/yashedp/travelamulet-api` | 8080 | `GET /health` | `GET /health` |
| `ai` | `ghcr.io/yashedp/travelamulet-ai` | 8000 | `GET /healthz` | `GET /readyz` |

`GET /health` reports only that the API process answers. It does not check the
database or the AI service. The API exits at start-up when it cannot reach its
database, and Kubernetes starts it again.

The `ai` Rollout prefers the node labelled `travelamulet.dev/role=stateless`,
and `api` the one labelled `travelamulet.dev/role=stateful`, beside the database.

Run `make deploy-check` after changing a file in `deploy/`.

## What The API Needs To Start

A PostgreSQL database, empty on the first start, and a Secret named `api-secrets`
in the `travelamulet` namespace. In the cluster it comes from
`deploy/overlays/home/api-secrets.sealed.yaml`; see
[Add or change a secret](../platform.md#add-or-change-a-secret). The pod waits with `CreateContainerConfigError`
until the Secret exists. All of these keys are required:

| Key | Value |
| --- | --- |
| `DB_CONNECTION` | `postgres://USER:PASSWORD@HOST:5432/DATABASE?sslmode=...` |
| `ACCESS_TOKEN_SIGNING_KEY` | Output of `make access-token-key` |
| `OAUTH_STATE_ENCRYPTION_KEY` | 32 random bytes in base64: `openssl rand -base64 32` |
| `API_KEY_HASH_PEPPER` | A different 32 random bytes in base64 |
| `RESEND_API_KEY` | Resend API key. The API starts with any value, but sign-in emails need a real one. The cluster has a placeholder for now, so no email is sent |

`GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GITHUB_CLIENT_ID`,
`GITHUB_CLIENT_SECRET`, and `SENTRY_DSN` are optional keys of the same Secret.

These settings are not secret and live in the `api` ConfigMap:

| Setting | Where |
| --- | --- |
| `APP_NAME`, `APP_ENV`, `AI_SERVICE_URL`, `DB_DRIVER`, `API_KEY_PREFIX`, `OTEL_SERVICE_NAME` | `deploy/base` |
| `APP_URL`, `FRONTEND_URL`, `CORS_ALLOWED_ORIGINS` | `deploy/overlays/home` |
| `TRUSTED_PROXY_CIDRS`, `CLIENT_IP_HEADER_STRATEGY` | `deploy/overlays/home`; [The visitor's address](../platform.md#the-visitors-address) explains them |
| `ASK_*`, `TRIPS_PER_USER` | Not set: the [defaults](../configuration.md#questions-and-trips) apply |
| `EMAIL_FROM`, `SUPPORT_EMAIL` | Not set yet. Set them with the email domain. Until then `GET /v1/session` has no `support_email` |

The AI service and the CronJob `advisory-refresh`, which uses its image, take the database's
address from `DB_CONNECTION`: see [Tools](../tools.md#us-travel-advisory).
Search reads the database over read-only connections. The AI service is not ready until an [index version](../search-data.md#commands) is active, so in a new cluster
load the search data once. The API starts without it.

Keep one `api` copy for now: the rate limits for sign-in and API keys are held in memory, and the
migrations take no lock. During a release two versions run, of which [only the new one migrates](../releases.md#migrations).

## Scheduled Cleanup

The API image also holds `./dbcleanup`, which deletes expired sign-in data. It
needs the API's environment and should run hourly with its own
`OTEL_SERVICE_NAME`, such as `travelamulet-cleanup`. No CronJob runs it yet.

## Monitoring

Both services print JSON lines on stdout and send traces and metrics over
OTLP/HTTP to `OTEL_EXPORTER_OTLP_ENDPOINT`, a value of the `telemetry` ConfigMap.
It is empty in `deploy/base`, which keeps export off, and `deploy/overlays/home`
sets it to the collector on the pod's own node. Use the collector's HTTP port (4318), not its gRPC port (4317). A collector that is down never blocks
a start or a request; the telemetry is dropped.

## Operational Expectations

Run database migrations, health checks, logs, and backups as normal production operations.

The public Scalar API reference loads a pinned browser bundle from jsDelivr, while its OpenAPI document and all request-testing traffic remain on the deployed API origin.
Verify `/docs/api/` after deployment and confirm `/docs/session/` returns `404` in production.
Verify `/.well-known/jwks.json` publishes the expected `kid`.
