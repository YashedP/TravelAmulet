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

COPY README.md ./
COPY src ./src
RUN uv sync --locked --no-dev --no-editable

# Deploy stage
FROM python:3.12-slim-trixie
WORKDIR /app

RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin app

COPY --from=build /app/.venv /app/.venv

ARG VERSION=dev
ENV APP_ENV=production \
    APP_VERSION=$VERSION \
    PATH=/app/.venv/bin:$PATH \
    PORT=8000 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Numeric, so Kubernetes can check that the user is not root.
USER 10001

EXPOSE 8000

ENTRYPOINT ["python", "-m", "travelamulet_ai"]
