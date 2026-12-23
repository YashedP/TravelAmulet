# TravelAmulet AI service

The Python service behind the Go API. It answers only inside the cluster; the
Go API is its one caller. For now it has health checks and a hello endpoint.
Search and answers come in later phases.

| Path | Purpose |
| --- | --- |
| `GET /healthz` | Liveness: the process answers |
| `GET /readyz` | Readiness: the service can take traffic |
| `GET /v1/hello` | The service's name and version |

```bash
uv sync
uv run python -m travelamulet_ai   # http://localhost:8000
uv run pytest
```

`make ai-verify` in the repository root runs the lint, format, and test checks.
Tests never use the network or a model API.

## Settings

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
