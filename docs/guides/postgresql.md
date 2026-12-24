---
title: "PostgreSQL"
description: "Use PostgreSQL instead of SQLite"
order: 32
---

# PostgreSQL

The cluster and Compose use PostgreSQL. SQLite is the default for `make run-native`
and suits one process without search. Choose PostgreSQL (`DB_DRIVER=pgx` and a
`DB_CONNECTION` URL) for several app instances, stronger backup and restore
tooling, or [search data](../search-data.md). Migrations and repository SQL support
both, except the search tables, which only PostgreSQL has.

At start-up the API creates its tables with embedded migrations, so its database
user needs the right to create tables in its schema.

The server must have the [pgvector](https://github.com/pgvector/pgvector) extension
installed, as the `pgvector/pgvector` images do. Only a superuser can create it in a
database. Where the API's user is not one, as in the cluster, a superuser runs
`CREATE EXTENSION vector` before the API's first start; the migration then finds it
and goes on. The cluster's first start already does this.

**In the cluster a statement may take a minute.** The role has limits:
[Limits in the database](../platform.md#limits-in-the-database). A migration that can take longer on
the full data begins with `SET LOCAL statement_timeout = 0;`. Otherwise it is undone after a minute,
and the API starts again and again.

**A migration only adds,** because the old version runs on: [Migrations](../releases.md#migrations).

## Tests

Tests that need PostgreSQL read `TRAVELAMULET_POSTGRES_TEST_DSN` and are skipped
without it. `make with-test-db TARGET=test` starts a temporary pgvector container
that keeps its data in memory, runs the target against it, and removes it.
`make verify` and CI always run these tests. Every test makes a schema of its own.

The product behavior should be the same across supported databases. Database
differences should stay behind migrations and repositories, not leak into
frontend or product decisions.
