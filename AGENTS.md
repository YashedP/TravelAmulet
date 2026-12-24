# AGENTS.md

## Custom rules

### Documentation contract

- Before editing, match the work to every routing row and read the union of matching documents completely.
- Linked documents are mandatory for their scope; `AGENTS.md` wins conflicts, which must be reconciled in the same change.
- Update this manifest when adding or renaming a subsystem or guide.
- Regenerate and review OpenAPI files through repository tooling; never edit them manually.

### Documentation routing

| Work involving | Required reading |
| --- | --- |
| Understanding the project, inventorying capabilities, or removing/replacing subsystems | [`docs/introduction.md`](docs/introduction.md), [`docs/capabilities.md`](docs/capabilities.md), [`docs/philosophy.md`](docs/philosophy.md) |
| Backend architecture, the identity/product boundary, handlers, services, repositories, API contracts, validation, contexts, timestamps, migrations, or dependency interfaces | [`docs/architecture.md`](docs/architecture.md) |
| Local setup, configuration, environment variables, secrets, or provider wiring | [`docs/installation.md`](docs/installation.md), [`docs/configuration.md`](docs/configuration.md), [`docs/features/security.md`](docs/features/security.md) |
| Authentication, OAuth, email codes, passwords, onboarding, sessions, access or refresh tokens, signing keys, principals, or recent auth | [`docs/features/authentication.md`](docs/features/authentication.md), [`docs/features/sessions.md`](docs/features/sessions.md), [`docs/features/security.md`](docs/features/security.md) |
| Cookies, CSRF, CORS, middleware, client IPs, rate limits, or webhooks | [`docs/features/security.md`](docs/features/security.md) |
| API credentials or machine authorization | [`docs/features/api-credentials.md`](docs/features/api-credentials.md), [`docs/features/security.md`](docs/features/security.md) |
| Transactional email | [`docs/features/email-system.md`](docs/features/email-system.md), [`docs/features/security.md`](docs/features/security.md) |
| Markdown content, documentation APIs, legal content, or SEO | [`docs/features/markdown-content.md`](docs/features/markdown-content.md), [`docs/features/legal-pages.md`](docs/features/legal-pages.md), [`docs/features/seo.md`](docs/features/seo.md) |
| Logging, observability, Sentry, redaction, or operational PII | [`docs/features/logging.md`](docs/features/logging.md), [`docs/features/security.md`](docs/features/security.md) |
| SQLite, PostgreSQL, repository SQL, or database migrations | [`docs/architecture.md`](docs/architecture.md), [`docs/guides/postgresql.md`](docs/guides/postgresql.md) |
| Deployment, Kubernetes files, GitHub Actions, containers, proxies, cleanup, runtime dependencies, or timezones | [`docs/guides/deployment.md`](docs/guides/deployment.md), [`docs/configuration.md`](docs/configuration.md), [`docs/features/security.md`](docs/features/security.md) |
| The cluster's platform: Argo CD, secrets, the database, the tunnel, DNS, telemetry, or anything else in `deploy/platform` or `deploy/argocd` | [`docs/platform.md`](docs/platform.md), [`docs/guides/deployment.md`](docs/guides/deployment.md) |
| Wikivoyage loading, wikitext cleaning, passages, embeddings, or index versions | [`docs/search-data.md`](docs/search-data.md), [`ai/README.md`](ai/README.md), [`docs/guides/postgresql.md`](docs/guides/postgresql.md) |
| Changing the embedding model, or switching between index versions | [`docs/model-switch.md`](docs/model-switch.md), [`docs/search-data.md`](docs/search-data.md) |
| Kafka, its topics and messages, the edit stream, the outbox, the embedding worker, or how a page update reaches search | [`docs/live-updates.md`](docs/live-updates.md), [`docs/kafka-failover-test.md`](docs/kafka-failover-test.md), [`docs/search-data.md`](docs/search-data.md), [`docs/platform.md`](docs/platform.md) |
| Language-model calls, prompts, the daily budget, or going live with OpenAI | [`docs/model-interface.md`](docs/model-interface.md), [`docs/launch-checklist.md`](docs/launch-checklist.md), [`docs/launch-model-choice.md`](docs/launch-model-choice.md), [`docs/runbooks/launch-day.md`](docs/runbooks/launch-day.md), [`ai/README.md`](ai/README.md) |
| How a question is read, answered, cited, or declined; prompts of an answer; prompt injection; the answer tests | [`docs/answering.md`](docs/answering.md), [`docs/model-interface.md`](docs/model-interface.md), [`docs/internal-api.md`](docs/internal-api.md), [`evals/README.md`](evals/README.md) |
| Climate, travel advisories, or the tools a model can call | [`docs/tools.md`](docs/tools.md), [`ai/README.md`](ai/README.md) |
| Questions, answers, streaming, the answer cache, limits on asking, place pages, recent changes, or saved trips | [`docs/public-api.md`](docs/public-api.md), [`docs/architecture.md`](docs/architecture.md), [`docs/features/security.md`](docs/features/security.md) |
| Anything between the Go API and the AI service | [`docs/internal-api.md`](docs/internal-api.md), [`ai/README.md`](ai/README.md) |
| Search, ranking, the question set, or anything that changes what search returns | [`docs/search-quality.md`](docs/search-quality.md), [`evals/README.md`](evals/README.md), [`ai/README.md`](ai/README.md) |
| Releases, Argo Rollouts, how a new version is judged, or what a database migration may do | [`docs/releases.md`](docs/releases.md), [`docs/platform.md`](docs/platform.md) |
| Reliability targets, alerts, runbooks, load tests, or failure drills | [`docs/reliability.md`](docs/reliability.md), [`docs/failure-drills.md`](docs/failure-drills.md), [`docs/runbooks/_index.md`](docs/runbooks/_index.md), [`docs/load-test.md`](docs/load-test.md) |
| The Python AI service | [`ai/README.md`](ai/README.md) |
| Taking a fix from the Go boilerplate this API started from | [`docs/guides/updating.md`](docs/guides/updating.md) |
| Tests, fixtures, provider fakes, migration verification, or coverage decisions | [`docs/test-coverage-audit.md`](docs/test-coverage-audit.md) |
| OpenAPI generation, Scalar API reference pages, or documentation routes | [`docs/guides/api-reference.md`](docs/guides/api-reference.md), [`docs/features/security.md`](docs/features/security.md) |

### Always-on project rules

- Before schema or API work, define the product glossary, user scenarios, and route access matrix across session, API-key, capability-token, and webhook trust; persist no speculative resources, states, enums, or policy without a concrete product or operational need.
- Keep routes, Swag annotations, generated OpenAPI documents, Scalar reference pages, and Bruno synchronized.
- Before every commit or handoff, run `make verify`, review generated diffs, and fix introduced failures.
- Type every hand-written query as the role `travelamulet_reader`: [Limits in the database](docs/platform.md#limits-in-the-database).
- The old and the new version run side by side during a release, so a migration only adds: [Migrations](docs/releases.md#migrations).
- Never log or expose raw tokens, secrets, credentials, authorization headers, provider secrets, or arbitrary unsanitized request values.

You are working inside **TravelAmulet**: a Go API at the repository root, a Python AI service in `ai/`, and Kubernetes files in `deploy/`. The website lives in another repository. The rules below are for the Go API unless they name another part.

**This repository is public.** Never commit secrets, real passwords, private host names, internal IP addresses, or personal email addresses, in files or in commit messages. Use placeholders such as `api.travelamulet.example`. Allowed: the public host names under `yashjani.com`, encrypted `*.sealed.yaml` files, and k3s's default pod network range, which every k3s cluster has.

## Stack

- **Go 1.27**, standard library `net/http` router.
- **sqlx** with raw SQL. SQLite by default, PostgreSQL through `DB_DRIVER=pgx`.
- **goose** migrations embedded and run on startup. They hold the whole schema, including the tables the Python commands write.
- **Signed JWT access tokens** (five minutes, ML-DSA-44 by default) and rotating opaque refresh tokens in HttpOnly cookies, anchored to server-side session rows; the API is the token issuer.
- **Problem Details JSON** for API errors.
- **Resend** for email and optional Sentry error tracking.
- **OpenTelemetry** traces and metrics over OTLP/HTTP through `internal/telemetry`; logs stay JSON on stdout.
- **AI service**: Python 3.12, FastAPI, `uv`, `ruff`, and `pytest`. Its tests never use the network or a model API.
- **OpenAPI 3.1** generated with `swaggo/swag` and presented with Scalar; public API-key docs are served at `/docs/api/*`, and non-production browser/session development docs are served at `/docs/session/*`.

## House Rules

- Use the stdlib router. Do not add Chi, Gin, Echo, or another web framework.
- Keep Handler -> Service -> Repository boundaries clear.
- Keep the identity boundary: only `internal/identity/store` names identity tables (`users`, `sessions`, `superseded_refresh_tokens`, `email_auth_challenges`, `auth_grants`, `auth_identities`); product code reaches identity through interfaces it declares; `internal/identity` never imports service, repository, handler, middleware, or routes packages. `users` holds identity columns only; `LockUserOwning` is the one place product SQL text crosses into identity storage. `depguard` and `internal/identity/boundary_test.go` enforce it.
- API routes live under `/v1/*` and return JSON resources or Problem Details errors.
- New internal JSON keys use lower snake_case unless an external contract requires otherwise.
- API mutations require `X-CSRF-Token`; `/v1/session` returns the current CSRF token.
- Browser auth uses access- and refresh-token cookies backed by a session row. Accept access tokens only from their cookie, never from `Authorization`; recent-auth routes and `GET /v1/session` read the session row. Do not add browser credentials that are not backed by a session row.
- Handlers read the caller only from the request principal; product code depends on its subject alone.
- Do not add backend-rendered product UI, frontend assets, server-rendered product files, or frontend routes.
- The stdlib-served Scalar shell under `/docs/*` is the narrow exception for presenting backend-owned API contracts; `/.well-known/jwks.json` and `/.well-known/oauth-authorization-server` live outside `/v1` because their specifications fix the paths.
- Keep dependencies boring and justified.

## Architecture

```text
HTTP request
  -> Handler     (internal/handler)        parse, validate, serialize API responses
  -> Service     (internal/service)        product business logic and transactions
                 (internal/identity)       sign-in, sessions, tokens, credentials
  -> Repository  (internal/repository)     product raw SQL
                 (internal/identity/store) identity raw SQL
  -> Database
```

One process plays three roles: identity (`internal/identity`, a future auth server), the web session (cookies, CSRF, and auth handlers turning identity results into browser responses), and the product API (resource server; sees only the principal). Everything is wired in `internal/app/app.go`; routes are registered in `internal/routes/routes.go`, with identity-owned routes in `registerIdentityRoutes`.

## Adding a Backend Feature

1. Add model types in `internal/model`.
2. Add raw SQL repository methods in `internal/repository` (identity tables: `internal/identity/store`, called only from `internal/identity`).
3. Add service behavior in `internal/service`; reach identity through a narrow interface over `*identity.Service`.
4. Add JSON handler methods in `internal/handler`.
5. Wire dependencies in `internal/app/app.go`.
6. Register `/v1/*` routes in `internal/routes/routes.go`.
7. Add Swag annotations and focused tests.
8. Add a migration if persistent storage changes.

## Commands

- `make run` starts both services with Compose; `make run-native` and `make run-ai` start them without containers.
- `make verify` is the single complete release gate: tests, race detection, coverage, vulnerability scanning, linting, generated API contracts, all shipped binaries, Compose configurations, Kubernetes files, the AI service's lint, format, and tests, and both container images.

Use targeted Make targets for fast iteration when useful, but before every commit or handoff run `make verify` and fix all introduced failures. Credential-dependent live provider smoke tests remain separate and require explicit user initiation.

## Where To Look

| Topic | Code |
| --- | --- |
| Routes | `internal/routes/routes.go` |
| Dependency wiring | `internal/app/app.go` |
| Config | `internal/config/config.go`, `.env.example` |
| Logging, tracing, metrics | `internal/logger/`, `internal/telemetry/`, `internal/middleware/logging.go` |
| AI service and its client | `ai/`, `internal/aiservice/` |
| Cluster files and image publishing | `deploy/`, `.github/workflows/images.yml` |
| API helpers | `internal/api/` |
| Identity (sign-in, sessions, refresh, recent auth) | `internal/identity/`, `internal/identity/store/`, `internal/authtoken/`, `internal/oidcverify/` |
| Web session (cookies, CSRF, auth handlers) | `internal/httpcookie/`, `internal/middleware/`, `internal/handler/{auth,account,session}.go`, `internal/model/principal.go` |
| Identity/product boundary | `internal/identity/identity.go` (`accountProducts`), `internal/service/account_hooks.go`, `internal/repository/account.go`, `.golangci.yml` (`depguard`), `internal/identity/boundary_test.go` |
| Answers, places, trips | `internal/{handler,service,repository}/{answer,place,trip}*.go`, `internal/api/events.go`, `internal/app/travel_*_test.go` |
| Content APIs | `internal/service/{docs,legal}.go`, `internal/handler/content.go` |
| Migrations | `internal/db/migrations/` |
| Search data: dump, cleaning, passages, vectors | `ai/src/travelamulet_ai/{load,corpus,embed,embedding,index_versions}.py`, `ai/src/travelamulet_ai/wikivoyage/` |
| Model calls and prompts; climate and advisories | `ai/src/travelamulet_ai/llm/`, `ai/src/travelamulet_ai/tools/` |
| Search: words, vectors, merging, re-ranking, limits, and the endpoint | `ai/src/travelamulet_ai/search/` |
| Answers: reading the question, the graph, the citation check, the endpoint | `ai/src/travelamulet_ai/answers/`, `ai/src/travelamulet_ai/regions.py` |
| Passages that speak to a model | `ai/src/travelamulet_ai/scan.py`, `ai/src/travelamulet_ai/rescan.py` |
| Live updates: Kafka topics, messages, and the Go processes | `events/`, `internal/events/`, `internal/pipeline/`, `cmd/pipeline/`; the embedding worker: `ai/src/travelamulet_ai/updates/` |
| Search quality: questions, judgments, and the scoring command | `evals/` |
| Load test scripts | `loadtest/` |
| Kafka failover test, run by hand | `experiments/kafka-failover/` |

## Existing Backend Surface

The API currently includes questions with streamed answers, an answer cache, place pages, recent changes, saved trips, a hello endpoint that calls the AI service, auth with JWT access tokens and JWKS discovery, account/profile APIs, API keys, content APIs for docs/legal markdown, SEO endpoints, Scalar API reference pages backed by generated OpenAPI, structured logging with trace ids, OpenTelemetry traces and metrics, and optional Sentry error tracking.
