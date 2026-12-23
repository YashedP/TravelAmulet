-- +goose Up
-- The travel features use only PostgreSQL. This file keeps the two histories at the same number.
SELECT 1;

-- +goose Down
SELECT 1;
