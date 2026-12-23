---
title: "Installation"
description: "Install and run the backend API service"
order: 2
---

# Installation

A local setup needs Go, Docker, and [uv](https://docs.astral.sh/uv/) for the
Python service. Neither database needs setup: Compose starts PostgreSQL, and
running without containers uses SQLite.

## Local Setup

Clone the repository, copy the example environment file, fill in any required
local provider values, and run the backend from the repository root.
The default workflow uses Docker Compose, with direct Go execution available for
developers who do not want to run the container. `make run` combines the
internal-only base Compose definition with the development overlay, runs both
services with PostgreSQL, and publishes the API at `http://localhost:8090` and the
database at `localhost:5433`.

Without containers, run `make run-ai` and `make run-native` in two terminals.
The API finds the AI service at `AI_SERVICE_URL`, `http://localhost:8000` by
default.

Development does not need an access-token signing key: without
`ACCESS_TOKEN_SIGNING_KEY` the backend generates an ephemeral ML-DSA-44 key at
startup, so browsers refresh their access tokens after a restart.

## Verification

Before handing code to another developer, run the project checks for tests,
build, generated API docs, and lint. Generated API docs should be committed only
when the public contract intentionally changes.

## Frontend Development

This repo does not include frontend UI. Run the frontend separately and point
browser API, auth handoff, and provider callback traffic to the backend as
appropriate for your local environment.
