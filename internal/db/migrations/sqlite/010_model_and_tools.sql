-- +goose Up
-- These tables belong to the Python AI service, which uses only PostgreSQL. This
-- file keeps the two histories at the same number.
SELECT 1;

-- +goose Down
SELECT 1;
