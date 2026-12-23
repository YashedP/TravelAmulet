package pipeline

import (
	"context"
	"encoding/json"
	"fmt"
	"log/slog"
	"time"

	"github.com/jmoiron/sqlx"
	"github.com/twmb/franz-go/pkg/kgo"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/metric"
	"go.opentelemetry.io/otel/propagation"
	"go.opentelemetry.io/otel/trace"

	"github.com/YashedP/TravelAmulet/internal/telemetry"
)

const (
	relayEvery = time.Second
	relayBatch = 200
	cleanEvery = time.Hour
	// outboxKept is for people who want to see what was sent.
	outboxKept  = 24 * time.Hour
	changesKept = 90 * 24 * time.Hour
)

// Relay sends the outbox to Kafka.
//
// Within one transaction it locks some unsent rows, sends them, and marks them.
// A crash after sending and before the commit sends them again, which the
// receivers must accept: this is at-least-once, not exactly-once.
type Relay struct {
	db    *sqlx.DB
	kafka kafkaClient
	sent  metric.Int64Counter
}

func NewRelay(db *sqlx.DB, kafka kafkaClient) *Relay {
	return &Relay{db: db, kafka: kafka, sent: telemetry.Counter("travelamulet.outbox.sent", "Outbox messages sent to Kafka")}
}

// Run sends until ctx ends. A failure is tried again: the rows are still there.
func (r *Relay) Run(ctx context.Context) error {
	wait := relayEvery

	var cleanedAt time.Time

	for ctx.Err() == nil {
		count, err := r.sendBatch(ctx)

		switch {
		case err != nil && ctx.Err() == nil:
			slog.WarnContext(ctx, "outbox not sent", "error", err)

			wait = min(wait*2, longestRetry) //nolint:mnd // Doubling.
		case count == relayBatch:
			// There is more.
			continue
		default:
			wait = relayEvery
		}

		if time.Since(cleanedAt) > cleanEvery {
			cleanedAt = time.Now()

			if err := r.clean(ctx); err != nil && ctx.Err() == nil {
				slog.WarnContext(ctx, "old pipeline rows not deleted", "error", err)
			}
		}

		sleep(ctx, wait)
	}

	return nil
}

type outboxRow struct {
	ID      int64  `db:"id"`
	Topic   string `db:"topic"`
	Key     string `db:"key"`
	Payload []byte `db:"payload"`
	Headers []byte `db:"headers"`
}

func (r *Relay) sendBatch(ctx context.Context) (count int, err error) {
	err = telemetry.RunJob(ctx, "relay outbox", func(ctx context.Context, job *telemetry.Job) error {
		transaction, err := r.db.BeginTxx(ctx, nil)
		if err != nil {
			return fmt.Errorf("begin: %w", err)
		}

		defer func() { _ = transaction.Rollback() }()

		var rows []outboxRow
		// SKIP LOCKED lets a second relay take other rows instead of waiting.
		if err := transaction.SelectContext(ctx, &rows, `
			SELECT id, topic, key, payload, headers FROM outbox
			WHERE sent_at IS NULL ORDER BY id LIMIT $1 FOR UPDATE SKIP LOCKED
		`, relayBatch); err != nil {
			return fmt.Errorf("read outbox: %w", err)
		}

		count = len(rows)
		if count == 0 {
			job.Idle()

			return nil
		}

		if err := r.send(ctx, rows); err != nil {
			return err
		}

		ids := make([]int64, 0, count)
		for _, row := range rows {
			ids = append(ids, row.ID)
		}

		if _, err := transaction.ExecContext(ctx, `UPDATE outbox SET sent_at = clock_timestamp() WHERE id = ANY($1)`, ids); err != nil {
			return fmt.Errorf("mark outbox: %w", err)
		}

		if err := transaction.Commit(); err != nil {
			return fmt.Errorf("commit: %w", err)
		}

		job.SetAttributes(attribute.Int("outbox.sent", count))
		r.sent.Add(ctx, int64(count))

		return nil
	})

	return count, err //nolint:wrapcheck // Our own errors.
}

func (r *Relay) send(ctx context.Context, rows []outboxRow) (err error) {
	records := make([]*kgo.Record, 0, len(rows))
	spans := make([]trace.Span, 0, len(rows))

	defer func() {
		for _, span := range spans {
			markSpan(span, err)
			span.End()
		}
	}()

	for _, row := range rows {
		headers := map[string]string{}
		if err := json.Unmarshal(row.Headers, &headers); err != nil {
			return fmt.Errorf("read headers of outbox row %d: %w", row.ID, err)
		}

		// The change's own trace goes on here, not the relay's.
		change := otel.GetTextMapPropagator().Extract(ctx, propagation.MapCarrier(headers))
		change, span := telemetry.Tracer().Start(change, "send outbox message", trace.WithSpanKind(trace.SpanKindProducer),
			trace.WithAttributes(attribute.Int64("outbox.id", row.ID), attribute.String("messaging.destination.name", row.Topic)))
		spans = append(spans, span)

		otel.GetTextMapPropagator().Inject(change, propagation.MapCarrier(headers))

		record := &kgo.Record{Topic: row.Topic, Key: []byte(row.Key), Value: row.Payload}
		for name, value := range headers {
			record.Headers = append(record.Headers, kgo.RecordHeader{Key: name, Value: []byte(value)})
		}

		records = append(records, record)
	}

	if err := r.kafka.ProduceSync(ctx, records...).FirstErr(); err != nil {
		return fmt.Errorf("send outbox: %w", err)
	}

	return nil
}

func (r *Relay) clean(ctx context.Context) error {
	if _, err := r.db.ExecContext(ctx, `DELETE FROM outbox WHERE sent_at < clock_timestamp() - make_interval(secs => $1)`, outboxKept.Seconds()); err != nil {
		return fmt.Errorf("delete sent messages: %w", err)
	}

	if _, err := r.db.ExecContext(ctx, `DELETE FROM article_changes WHERE stored_at < clock_timestamp() - make_interval(secs => $1)`, changesKept.Seconds()); err != nil {
		return fmt.Errorf("delete old changes: %w", err)
	}

	return nil
}
