#!/bin/bash
# Creates the application's user and database, and turns pgvector on in it.
# The image runs this once, on the first start with an empty data folder.
set -euo pipefail

psql -v ON_ERROR_STOP=1 -v password="$APP_PASSWORD" --username "$POSTGRES_USER" --dbname postgres <<'SQL'
CREATE ROLE travelamulet LOGIN PASSWORD :'password';
CREATE DATABASE travelamulet OWNER travelamulet;
REVOKE CONNECT ON DATABASE travelamulet FROM PUBLIC;
SQL

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname travelamulet -c 'CREATE EXTENSION vector'
