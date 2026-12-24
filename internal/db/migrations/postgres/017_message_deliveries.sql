-- +goose Up
-- How often a message was handed to an embedding worker that has not finished it. A worker that is
-- killed by the page itself, such as by its memory, cannot count, and Kafka does not. The row is
-- there only while the message is worked on, or after a crash.
CREATE TABLE message_deliveries (
    topic TEXT NOT NULL,
    partition_id INTEGER NOT NULL,
    message_offset BIGINT NOT NULL,
    deliveries INTEGER NOT NULL,
    delivered_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (topic, partition_id, message_offset)
);

-- +goose Down
DROP TABLE message_deliveries;
