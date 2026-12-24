package pipeline

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"sync"
	"time"

	"github.com/jmoiron/sqlx"
	"github.com/twmb/franz-go/pkg/kadm"
	"github.com/twmb/franz-go/pkg/kerr"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/metric"

	"github.com/YashedP/TravelAmulet/internal/events"
	"github.com/YashedP/TravelAmulet/internal/telemetry"
)

const (
	measureEvery = 15 * time.Second
	// measurementValid is how long the last numbers are reported when new ones
	// fail. After that there are none, which an alert can notice.
	measurementValid = 2 * time.Minute
)

// Lag is how many messages of a topic a group has not handled.
type Lag struct {
	Group string
	Topic string
	Count int64
}

// Backlog is the work that waits at one moment.
type Backlog struct {
	Lags []Lag
	// Outbox is the number of unsent rows, and OutboxAge the oldest one's age.
	Outbox    int64
	OutboxAge time.Duration
}

// watchedGroups are the consumer groups and what they read. The last one's lag
// is the number of dead letters that nobody has replayed.
func watchedGroups() []Lag {
	return []Lag{
		{Group: events.GroupFilter, Topic: events.TopicWikiEdits},
		{Group: events.GroupFetch, Topic: events.TopicPageChanges},
		{Group: events.GroupWorker, Topic: events.TopicEmbeddingRequests},
		{Group: events.GroupReplay, Topic: events.TopicDeadLetters},
	}
}

// Monitor measures the backlog from outside. A consumer cannot report its own
// lag while it is stopped, and the worker is stopped most of the time.
type Monitor struct {
	db    *sqlx.DB
	admin *kadm.Client

	mu         sync.Mutex
	last       Backlog
	measuredAt time.Time
}

func NewMonitor(db *sqlx.DB, admin *kadm.Client) *Monitor {
	return &Monitor{db: db, admin: admin}
}

// Run measures until ctx ends.
func (m *Monitor) Run(ctx context.Context) error {
	m.register()

	for ctx.Err() == nil {
		backlog, err := m.Measure(ctx)
		if err == nil {
			m.mu.Lock()
			m.last, m.measuredAt = backlog, time.Now()
			m.mu.Unlock()
		} else if ctx.Err() == nil {
			slog.WarnContext(ctx, "backlog not measured", "error", err)
		}

		if err := m.measureDelays(ctx); err != nil && ctx.Err() == nil {
			slog.WarnContext(ctx, "delays not measured", "error", err)
		}

		sleep(ctx, measureEvery)
	}

	return nil
}

// Measure reads the whole backlog once.
func (m *Monitor) Measure(ctx context.Context) (Backlog, error) {
	var backlog Backlog

	for _, watched := range watchedGroups() {
		count, err := m.lag(ctx, watched.Group, watched.Topic)
		if err != nil {
			return backlog, err
		}

		watched.Count = count
		backlog.Lags = append(backlog.Lags, watched)
	}

	var seconds float64

	err := m.db.QueryRowContext(ctx, `
		SELECT count(*), COALESCE(EXTRACT(EPOCH FROM clock_timestamp() - min(created_at)), 0)::float8
		FROM outbox WHERE sent_at IS NULL
	`).Scan(&backlog.Outbox, &seconds)
	if err != nil {
		return backlog, fmt.Errorf("measure outbox: %w", err)
	}

	backlog.OutboxAge = time.Duration(seconds * float64(time.Second))

	return backlog, nil
}

// FetchSettles waits until few page changes wait for Wikivoyage.
func (m *Monitor) FetchSettles(ctx context.Context) error {
	const (
		few   = 5
		pause = 3 * time.Second
	)

	for {
		count, err := m.lag(ctx, events.GroupFetch, events.TopicPageChanges)
		if err != nil {
			return err
		}

		if count <= few {
			return nil
		}

		if !sleep(ctx, pause) {
			return fmt.Errorf("wait for Wikivoyage: %w", ctx.Err())
		}
	}
}

func (m *Monitor) register() {
	report := func(read func(Backlog, observer)) func(observer) {
		return func(observe observer) {
			m.mu.Lock()
			backlog, age := m.last, time.Since(m.measuredAt)
			m.mu.Unlock()

			if age < measurementValid {
				read(backlog, observe)
			}
		}
	}

	observeGauge("travelamulet.pipeline.lag", "Messages a consumer group has not handled", "{message}", report(func(backlog Backlog, observe observer) {
		for _, lag := range backlog.Lags {
			observe(float64(lag.Count), attribute.String("group", lag.Group), attribute.String("topic", lag.Topic))
		}
	}))
	observeGauge("travelamulet.outbox.waiting", "Outbox messages not sent yet", "{message}", report(func(backlog Backlog, observe observer) {
		observe(float64(backlog.Outbox))
	}))
	observeGauge("travelamulet.outbox.oldest_age", "Age of the oldest unsent outbox message", "s", report(func(backlog Backlog, observe observer) {
		observe(backlog.OutboxAge.Seconds())
	}))
}

// delayBuckets run from seconds to a day.
func delayBuckets() []float64 {
	return []float64{1, 5, 10, 20, 30, 45, 60, 90, 120, 180, 300, 600, 1200, 1800, 3600, 7200, 21600, 86400}
}

// measureDelays records how long each change took to become searchable. The
// worker writes the times, and this process reports them: the worker comes and
// goes, and a histogram needs one place that stays.
func (m *Monitor) measureDelays(ctx context.Context) error {
	var changes []struct {
		Read       float64 `db:"read"`
		Stored     float64 `db:"stored"`
		Embedded   float64 `db:"embedded"`
		Searchable float64 `db:"searchable"`
	}

	err := m.db.SelectContext(ctx, &changes, `
		UPDATE article_changes SET measured_at = clock_timestamp()
		WHERE searchable_at IS NOT NULL AND measured_at IS NULL
		RETURNING EXTRACT(EPOCH FROM read_at - edited_at)::float8 AS read,
		          EXTRACT(EPOCH FROM stored_at - read_at)::float8 AS stored,
		          EXTRACT(EPOCH FROM searchable_at - stored_at)::float8 AS embedded,
		          EXTRACT(EPOCH FROM searchable_at - edited_at)::float8 AS searchable
	`)
	if err != nil {
		return fmt.Errorf("read delays: %w", err)
	}

	total := telemetry.Histogram("travelamulet.edit.searchable.duration", "From an edit on Wikivoyage until search finds it", "s", delayBuckets()...)
	stages := telemetry.Histogram("travelamulet.edit.stage.duration", "The parts of travelamulet.edit.searchable.duration", "s", delayBuckets()...)

	for _, change := range changes {
		total.Record(ctx, change.Searchable)

		for stage, seconds := range map[string]float64{"read": change.Read, "store": change.Stored, "embed": change.Embedded} {
			stages.Record(ctx, seconds, metric.WithAttributes(attribute.String("stage", stage)))
		}
	}

	return nil
}

// lag counts from the oldest message for a group that has never committed.
func (m *Monitor) lag(ctx context.Context, group, topic string) (int64, error) {
	starts, err := m.admin.ListStartOffsets(ctx, topic)
	if err != nil {
		return 0, fmt.Errorf("read first offsets of %s: %w", topic, err)
	}

	ends, err := m.admin.ListEndOffsets(ctx, topic)
	if err != nil {
		return 0, fmt.Errorf("read last offsets of %s: %w", topic, err)
	}

	committed, err := m.admin.FetchOffsets(ctx, group)
	if err != nil && !errors.Is(err, kerr.GroupIDNotFound) {
		return 0, fmt.Errorf("read place of %s: %w", group, err)
	}

	var count int64

	for partition, end := range ends[topic] {
		if end.Err != nil {
			return 0, fmt.Errorf("read last offset of %s: %w", topic, end.Err)
		}

		from := int64(0)
		if start, found := starts.Lookup(topic, partition); found {
			from = start.Offset
		}

		if place, found := committed.Lookup(topic, partition); found {
			from = max(from, place.At)
		}

		count += max(end.Offset-from, 0)
	}

	return count, nil
}
