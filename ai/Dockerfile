# Build stage: the locked dependencies and the service in one virtual environment.
FROM python:3.12-slim-trixie AS build
COPY --from=ghcr.io/astral-sh/uv:0.14.0 /uv /usr/local/bin/uv
WORKDIR /app

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_CACHE=1 \
    UV_PYTHON_DOWNLOADS=never

# Dependencies first, so a code change does not install them again.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

# The models, in the image: a pod then starts without the internet, and every copy of a release
# runs the same files. Only these three modules are copied, so other changes keep this layer.
COPY src/travelamulet_ai/__init__.py src/travelamulet_ai/models.py src/travelamulet_ai/embedding.py \
    /fetch/travelamulet_ai/
COPY src/travelamulet_ai/search/__init__.py src/travelamulet_ai/search/rerank.py \
    /fetch/travelamulet_ai/search/
COPY src/travelamulet_ai/wikivoyage/__init__.py src/travelamulet_ai/wikivoyage/split.py \
    src/travelamulet_ai/wikivoyage/clean.py /fetch/travelamulet_ai/wikivoyage/
RUN PYTHONPATH=/fetch .venv/bin/python -m travelamulet_ai.models /models

COPY README.md ./
COPY src ./src
RUN uv sync --locked --no-dev --no-editable

# Deploy stage
FROM python:3.12-slim-trixie
WORKDIR /app

RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin app

COPY --from=build /models /app/models
COPY --from=build /app/.venv /app/.venv

ARG VERSION=dev
# ONNX Runtime reports to Microsoft unless it is told not to.
ENV APP_ENV=production \
    APP_VERSION=$VERSION \
    HF_HUB_OFFLINE=1 \
    ORT_DISABLE_TELEMETRY=1 \
    MODELS_DIR=/app/models \
    PATH=/app/.venv/bin:$PATH \
    PORT=8000 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Numeric, so Kubernetes can check that the user is not root.
USER 10001

EXPOSE 8000

ENTRYPOINT ["python", "-m", "travelamulet_ai"]
