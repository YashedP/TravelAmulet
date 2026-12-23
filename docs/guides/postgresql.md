---
title: "PostgreSQL"
description: "Use PostgreSQL instead of SQLite"
order: 32
---

# PostgreSQL

The cluster uses PostgreSQL. SQLite is the default everywhere else and suits one
container. Choose PostgreSQL
(`DB_DRIVER=pgx` and a `DB_CONNECTION` URL) for several app instances or stronger
backup and restore tooling. Migrations and repository SQL support both.

At start-up the API creates its tables with embedded migrations, so its database
user needs the right to create tables in its schema. No extension is needed yet; in the
cluster `pgvector` is already turned on in the API's database.

The product behavior should be the same across supported databases. Database
differences should stay behind migrations and repositories, not leak into
frontend or product decisions.
