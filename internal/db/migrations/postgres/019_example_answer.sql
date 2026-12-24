-- +goose Up
-- The one answer on the home page. The answer itself is a row of answers like any other,
-- and it stays because its expires_at is moved forward while it is named here.
CREATE TABLE example_answer (
    id SMALLINT PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    answer_id TEXT NULL,                -- not a foreign key: an older API deletes what expired
    next_try_at TIMESTAMPTZ(0) NOT NULL -- whoever moves this forward makes the next one
);

INSERT INTO example_answer (next_try_at) VALUES (now() - interval '1 minute');

-- +goose Down
DROP TABLE example_answer;
