-- +goose Up
-- Search data exists only in PostgreSQL, which has pgvector and full-text
-- search. This file keeps the two histories at the same number.
SELECT 1;

-- +goose Down
SELECT 1;
