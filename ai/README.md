# TravelAmulet AI service

The Python service behind the Go API. It answers only inside the cluster; the
Go API is its one caller. For now it has health checks and a hello endpoint.
Search and answers come in later phases.

| Path | Purpose |
| --- | --- |
| `GET /healthz` | Liveness: the process answers |
| `GET /readyz` | Readiness: the service can take traffic |
| `GET /v1/hello` | The service's name and version |
| `GET /v1/places/{id}/climate`, `/advisory` | A place's typical weather, and the US travel advisory for its country: [`docs/tools.md`](../docs/tools.md) |

```bash
uv sync
uv run python -m travelamulet_ai   # http://localhost:8000
uv run pytest
```

`make ai-verify` in the repository root runs the lint, format, and test checks.
Tests never use the network or a model API. Those that need PostgreSQL are skipped
without one: `make with-test-db TARGET=ai-test` runs them all.
`uv run pytest -m real_model` downloads the embedding model and checks that both ways
to run it agree; its CoreML half needs a Mac.

## Search data

[`docs/search-data.md`](../docs/search-data.md) explains these commands. The API's
migrations create the tables, so start the API once first.

```bash
uv run python -I -m travelamulet_ai.load DUMP.xml.bz2                # dry run
export DATABASE_URL=postgres://app:dev_password@localhost:5433/app   # Compose
uv run python -I -m travelamulet_ai.load DUMP.xml.bz2 --apply
uv run python -I -m travelamulet_ai.embed build                      # --coreml on a Mac
uv run python -I -m travelamulet_ai.embed activate 1
```

## Model and tools

[`docs/model-interface.md`](../docs/model-interface.md) explains how to call a language model
and how to run a local one. [`docs/tools.md`](../docs/tools.md) explains the climate and
advisory tools and their commands.

## Settings

The model's and the tools' settings are in those two documents.

| Variable | Default | Meaning |
| --- | --- | --- |
| `HOST`, `PORT` | `0.0.0.0`, `8000` | Listen address |
| `APP_ENV` | `development` | `env` in logs, `deployment.environment.name` in telemetry |
| `APP_VERSION` | `dev` | Set to the commit SHA by the image build |
| `LOG_LEVEL` | `INFO` | Lowest level printed |
| `OTEL_SERVICE_NAME` | `travelamulet-ai` | `service` in logs, `service.name` in telemetry |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | empty | Collector's OTLP/HTTP base URL, such as `http://collector.example:4318`. Empty keeps export off |

Logs are one JSON object per line on stdout, with the same field names as the
Go API (`time`, `level`, `msg`, `service`, `env`, `trace_id`, `span_id`).
