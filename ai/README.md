# TravelAmulet AI service

The Python service behind the Go API. It answers only inside the cluster; the
Go API is its one caller. It answers travel questions from Wikivoyage, with a source for every
claim, and it has two tools: climate and travel advisories. Without a language model, which is
how it runs until launch, an answer is the best places and their passages.

| Path | Purpose |
| --- | --- |
| `GET /healthz` | Liveness: the process answers |
| `GET /readyz` | Readiness: the models are loaded, the database answers, and its active index was made with the loaded model |
| `GET /v1/hello` | The service's name and version |
| `GET /v1/places/{id}/climate`, `/advisory` | A place's typical weather, and the US travel advisory for its country: [`docs/tools.md`](../docs/tools.md) |
| `POST /v3/answers` | A question answered as a stream of events: [`docs/internal-api.md`](../docs/internal-api.md) is the contract, [`docs/answering.md`](../docs/answering.md) the explanation |
| `GET /v3/answers/version` | The prompts and the model that would write the next answer |
| `POST /v1/search` | Places for a question, with the passages that support each |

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

## Search

```bash
curl -s localhost:8000/v1/search -H 'Content-Type: application/json' -d '{
  "query": "quiet island with good snorkelling, no cars",
  "filters": {"region_in": ["Southeast Asia"], "region_not_in": ["Bali"]}
}'
```

| Field | Default | Meaning |
| --- | --- | --- |
| `query` | | 1 to 500 characters |
| `version` | `hybrid_rerank` | `words`, `vectors`, `hybrid` (both, merged), or `hybrid_rerank` (merged, then ordered by a second model) |
| `limit` | 10 | Places to return, up to 50 |
| `passages_per_place` | 3 | Up to 10 |
| `rerank` | 20 | Passages the second model reads, up to 100. The other passages keep their order behind them, with score 0 |
| `index` | the active one | An [index version](../docs/search-data.md#one-table-per-index-version) that is `ready`, to compare it before it is active. The Go API never sends it |
| `filters.region_in`, `filters.region_not_in` | none | Article titles. A place is in a region when the region is above it in Wikivoyage's tree |
| `filters.kinds` | places to go to | `country`, `region`, `city`, `district`, `park`, `itinerary`, and on request `continent`, `topic`, `other` |

Each place has its passages, best first, with id, section, text, and score. A score orders one
answer; it means something else in every version. `stage_seconds` says where the time went.

| Status | When |
| --- | --- |
| 422 | The request is malformed, names regions without an article (`unknown_regions`), or an index version that is not ready |
| 503 | No database, no active index, or an index whose model is not in the image |
| 504 | Longer than `SEARCH_TIMEOUT_SECONDS` |

This endpoint gives a whole search or an error. Inside an answer, a stage that is slow is
[left out](../docs/answering.md#when-a-part-of-the-search-is-slow) instead, and counted in `travelamulet.search.left_out`.

Passages in `passage_flags` are never found: [`docs/search-data.md`](../docs/search-data.md#text-that-speaks-to-a-model).

Every stage (`limits`, `embed`, `words`, `vectors`, `merge`, `rerank`, `load`) is a span below the
request's, which also names the index version (`search.index.id`, `search.index.model`), and a point in the metrics `travelamulet.search.duration` and
`travelamulet.search.stage.duration`. The question is in neither.

An embedding model is in memory while an index version of it is `ready` or `active`. The service looks
every 15 seconds, so a new model is loaded before anyone switches to it.

The image holds the models at pinned revisions (`python -m travelamulet_ai.models FOLDER`
fetches them), so a pod starts without the internet. [`docs/search-quality.md`](../docs/search-quality.md)
has the measurements behind the choices, and [`evals/`](../evals) the command that makes them.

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

## Answers

```bash
curl -sN localhost:8000/v3/answers -H 'Content-Type: application/json' \
  -d '{"question": "Christmas markets in December, but not in Germany"}'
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
| `DATABASE_URL` | empty | PostgreSQL with the search tables. Empty keeps search off, and the tools store nothing |
| `MODELS_DIR` | empty | Folder with the models; the image sets it. Empty uses the library's cache and downloads |
| `MODEL_THREADS` | `4` | Threads per model |
| `SEARCH_TIMEOUT_SECONDS` | `5` | Time limit of one search |
| `ANSWER_TOTAL_TIMEOUT_SECONDS` | `75` | Time limit of a whole answer. The Go API gives up after 90 |
| `OTEL_SERVICE_NAME` | `travelamulet-ai` | `service` in logs, `service.name` in telemetry |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | empty | Collector's OTLP/HTTP base URL, such as `http://collector.example:4318`. Empty keeps export off |

Logs are one JSON object per line on stdout, with the same field names as the
Go API (`time`, `level`, `msg`, `service`, `env`, `trace_id`, `span_id`).
