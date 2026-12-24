---
title: "Introduction"
description: "What the TravelAmulet backend is"
order: 1
---

# Introduction

TravelAmulet answers "where should I go?" with places and cited sources from
Wikivoyage. This repository holds its backend: the Go API, the Python AI service
in `ai/`, and the Kubernetes files in `deploy/`. The website is a separate
repository.

## What It Provides

- Answers over Wikivoyage, with places and the passages behind them, streamed by the API ([Public API](public-api.md)). Without a language model they are search results.
- Place pages, recent changes, and saved trips.
- A check of the path from the API to the AI service (`GET /v1/hello`).
- Account authentication with sessions, email, password, and OAuth.
- Recent-auth checks for sensitive account changes.
- Account-owned API credentials for machine access.
- Profile, docs, and legal content support.
- Security boundaries for CSRF, CORS, rate limits, cookies, and webhooks.
- Structured logs and optional Sentry error tracking.

## Product Shape

The backend owns data, workflows, and provider integrations. The frontend owns
screens, routing, presentation, and user interaction.

This separation keeps the backend portable across React, Next.js, SvelteKit,
Vue, native apps, or any other client that can consume JSON APIs.
