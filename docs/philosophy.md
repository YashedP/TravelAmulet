---
title: "Philosophy"
description: "Design principles for the backend"
order: 5
---

# Philosophy

The backend stays small and explicit.

## Principles

- Prefer clear ownership over framework magic.
- Keep business behavior in services and persistence behavior in repositories.
- Authenticate browsers with short-lived signed access tokens anchored to server-side session rows, so other services can verify users offline while sensitive actions still revoke immediately.
- Keep provider integrations replaceable at the product boundary.
- Treat generated API contracts as developer tooling, not narrative docs.
- Let the frontend own product experience and visual design.

## Product Fit

The goal is not to be a universal platform. The goal is ordinary, strong
building blocks that one team can understand, change, and ship.
