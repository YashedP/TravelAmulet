---
title: "Configuration"
description: "Environment variables for the backend API service"
order: 3
---

# Configuration

Configuration controls how the backend identifies itself, talks to the frontend,
stores data, sends email, and protects browser sessions.

## Core Ideas

- The backend has its own public URL for API calls and OAuth
  callbacks.
- The frontend has its own public URL for user-facing app pages and redirect
  destinations.
- Production should fail fast when required secrets or provider settings are
  missing.
- Development should be easy to run locally while still using the same security
  model as production.

## Browser Auth Across Domains

When the frontend and backend are on different sibling subdomains, the backend
allows only explicitly trusted frontend origins to make cookie-backed browser
requests. Cookies can be scoped to the shared parent domain when both subdomains
belong to the same product.

For local development, keep cookie sharing simple and avoid setting a shared
domain. For production, use a shared cookie domain only when the frontend and API
are part of the same trusted site.

## Secrets

Session, OAuth, API-key, and email secrets should be separate. Reusing one secret across unrelated features makes rotation harder and
widens the blast radius of a leak.

## Access-Token Keys

The backend signs browser access tokens and is their issuer; `APP_URL` is both
the issuer and the audience. `ACCESS_TOKEN_EXPIRY` sets the access-token
lifetime (default `5m`), which is also how long revocation lags on ordinary
routes. Startup fails unless it is between `30s` and `15m` and no longer than
`SESSION_EXPIRY`.

Startup also fails if the widest access token the configured `APP_URL` and
signing key can produce, plus the cookie name, would exceed the 4,096-byte
browser cookie limit; browsers silently drop larger cookies. With ML-DSA-44 the
token is about 3.7 KB, which leaves room for an `APP_URL` of roughly 100 bytes.

`ACCESS_TOKEN_SIGNING_KEY` holds the active PKCS #8 PEM private key: ML-DSA-44
by default, or ES256 or RS256. Generate one with `make access-token-key`, which
prints single-line PEM with literal `\n` separators for env files, or mount a
PEM file and set `ACCESS_TOKEN_SIGNING_KEY_FILE` instead. Production refuses to
start without it; development uses an ephemeral key, so tokens do not survive a
restart and browsers refresh. Every instance must share the same key.

Rotate in two phases, so that no verifier ever sees a token signed by a key it
does not know yet:

1. **Publish.** Generate the new key and derive its public PEM with
   `go run ./cmd/accesstokenkey -public < new.pem`. Add that public key to
   `ACCESS_TOKEN_VERIFICATION_KEYS` (or `_FILE`) on every instance, keep
   signing with the old key, and wait longer than the JWKS cache lifetime
   (five minutes for `/.well-known/jwks.json`, or longer if an outside
   verifier caches longer).
2. **Switch.** Set the new key as `ACCESS_TOKEN_SIGNING_KEY` on every instance
   and keep the old key's public PEM (`-public < old.pem`) in
   `ACCESS_TOKEN_VERIFICATION_KEYS`; a verification key equal to the active key
   is ignored, so the new key's entry may stay. Remove the old public key only
   after one access-token lifetime plus the 5-second leeway and the JWKS cache
   lifetime have passed.

Outside verifiers should refetch the JWKS when they meet an unknown `kid`, at
most about once a minute, and key any revocation list on `jti` or `sid`, never
on the token string.

## Providers

Resend, Google, and GitHub are configured externally. The backend should know only the provider credentials and product-level identifiers it needs
to operate; product copy, screens, and customer-facing decisions stay outside
the backend.

## AI Service

`AI_SERVICE_URL` is the origin of the Python service, such as `http://ai:8000`.
Plain `http` is accepted because the call stays inside the cluster. Development
defaults to `http://localhost:8000`; production refuses to start without it. The
service may be down when the API starts: only the requests that need it fail,
with `502 ai_service_unavailable`.

## Questions And Trips

| Variable | Default | Meaning |
| --- | --- | --- |
| `ASK_RATE_LIMIT_REQUESTS` | `10` | Questions that one visitor may ask at once |
| `ASK_RATE_LIMIT_WINDOW` | `10m` | How long until that allowance is full again |
| `ASK_VISITOR_DAILY_WRITTEN_ANSWERS` | `20` | Written answers for each visitor and UTC day. More get search results |
| `ASK_TIMEOUT` | `90s` | For one whole answer |
| `ASK_CACHE_TTL` | `24h` | How long the same question gets the same answer |
| `ASK_RETENTION` | `72h` | How long an answer can be read again. At least 24 hours longer than the cache |
| `ASK_DEBUG_TRACE_QUESTIONS` | `false` | Put questions on trace spans. Production refuses to start with it |
| `TRIPS_PER_USER` | `100` | Saved trips for each user |

The number of written answers for everybody belongs to the AI service:
[`ANSWER_DAILY_LIMIT`](model-interface.md#settings). [Public API](public-api.md) explains the limits.

`APP_VERSION` is the version the API reports. The image build sets it to the
commit SHA; it is `dev` otherwise.

## Monitoring

Both variables are optional and use OpenTelemetry's standard names; see
[Logging](features/logging.md).

- `OTEL_SERVICE_NAME` names the process in the `service` log field and in
  traces and metrics. It defaults to `APP_NAME` in lower-kebab-case. Set it per
  process when several run from one image, such as an API and a worker.
- `OTEL_EXPORTER_OTLP_ENDPOINT` is the collector's OTLP/HTTP base URL, such as
  `http://collector.example:4318`. Leave it empty to keep trace and metric export off.
  Only OTLP over HTTP is supported, so the gRPC port (4317) does not work, and
  the per-signal endpoint variables are ignored. The value must be an `http` or
  `https` URL with a host, and no credentials, query string, or fragment. Any
  other value, such as `collector.example:4318` with no scheme, logs one warning at
  start-up and keeps export off.

In the cluster both come from the ConfigMaps in `deploy/`; see
[Deployment](guides/deployment.md#monitoring).

`APP_ENV` is reported as `deployment.environment.name`. The exporters also
honor the standard `OTEL_EXPORTER_OTLP_HEADERS`, `OTEL_EXPORTER_OTLP_TIMEOUT`,
`OTEL_EXPORTER_OTLP_COMPRESSION`, `OTEL_RESOURCE_ATTRIBUTES`, and
`OTEL_METRIC_EXPORT_INTERVAL` variables.

## Operational Defaults

SQLite is the default: `./data/app.db`, which is `/app/data/app.db` in the
container. Compose and the cluster use PostgreSQL (`DB_DRIVER=pgx`); Compose sets
both database variables itself.

The Python commands that load and embed [search data](search-data.md) read the same
kind of URL from `DATABASE_URL`. So do the AI service's
[model interface](model-interface.md#settings) and [tools](tools.md#commands).
