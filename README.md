# TravelAmulet

A travel assistant. Ask in plain English where to go, and get places with cited
sources from [Wikivoyage](https://www.wikivoyage.org/).

**Status:** being built. The Go API answers questions with search results, serves
place pages, and keeps saved trips ([`docs/public-api.md`](docs/public-api.md)).
Written answers, live updates, and parts of the diagram below are planned.

## Architecture

```text
                       Vercel: website (Next.js, separate repository)
                                      |
                            Cloudflare Tunnel (public address)
                                      |
  ========================= Kubernetes cluster (k3s) =========================
  Virtual machine                            Laptop
  (control plane, things with data)          (things without data)
  ---------------------------------          -------------------------------
  PostgreSQL + pgvector                      Python AI service x2
  Kafka (one broker)                         Embedding workers x1 to 2
  Go API                                     Go API (second copy)
  Stream reader, outbox relay                Cache
  Telemetry agent                            Argo CD, Argo Rollouts, KEDA
                                             Telemetry agent
  ============================================================================
            |                                           |
   Wikimedia edit stream                     Monitoring: Prometheus, Loki,
   Weather and advisory sources              Tempo, Grafana
```

| Path | What it is |
| --- | --- |
| [`cmd/`](cmd), [`internal/`](internal) | The Go API: questions, places, saved trips, accounts, sign-in, API keys, and rate limits |
| [`ai/`](ai) | The Python AI service (FastAPI) |
| [`deploy/`](deploy) | Kubernetes files (kustomize), followed by Argo CD |
| [`docs/`](docs) | Architecture, configuration, and operation |
| [`evals/`](evals) | 150 questions with known good places, to measure search and answers |

## Run

You need Go, Docker, and [uv](https://docs.astral.sh/uv/).

```bash
make setup                             # writes .env with generated development keys
make run                               # everything, API at http://localhost:8090
curl http://localhost:8090/v1/hello    # names and versions of both services
```

Without containers, run `make run-ai` and `make run-native` in two terminals.

The API reference is at `/docs/api/` while the server runs, and
`/docs/session/` covers browser sessions outside production.

## Verify

```bash
make tools    # once: the pinned Go tools
make verify
```

`make verify` checks both services: Go tests with the race detector and
coverage, vulnerability scan, linters, generated API contracts, Compose and
Kubernetes files, the AI service's lint, format, and tests, and both container
images. Tests never call a paid or external API.

## Deploy

A merge to `main` publishes both images and commits their tag to
`deploy/overlays/home`, and Argo CD applies it. See
[`docs/guides/deployment.md`](docs/guides/deployment.md) for what the services
need, and [`docs/platform.md`](docs/platform.md) for everything around them.

## Credits

- The original TravelAmulet was a 2024 hackathon project by a team including
  Joseph Helfenbein:
  [josephHelfenbein/travel-amulet](https://github.com/josephHelfenbein/travel-amulet).
  This repository is a new build of the idea.
- Travel text comes from [Wikivoyage](https://www.wikivoyage.org/) and its
  contributors under
  [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/).
