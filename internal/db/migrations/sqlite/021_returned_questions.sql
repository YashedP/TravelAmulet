-- +goose Up
-- ask_rate_limits is PostgreSQL only. This migration keeps the version numbers paired.
SELECT 1;

-- +goose Down
SELECT 1;
