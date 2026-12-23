package pipeline

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"net/http"
	"strconv"
	"strings"
	"sync/atomic"
	"time"

	"github.com/twmb/franz-go/pkg/kgo"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/metric"
	"go.opentelemetry.io/otel/trace"

	"github.com/YashedP/TravelAmulet/internal/events"
	"github.com/YashedP/TravelAmulet/internal/events/eventsv1"
	"github.com/YashedP/TravelAmulet/internal/telemetry"
)

const (
	// FeedURL is every change on every Wikimedia wiki.
	FeedURL = "https://stream.wikimedia.org/v2/stream/recentchange"
	// UserAgent says who we are, as Wikimedia's policy asks.
	UserAgent = "TravelAmulet/2.0 (https://github.com/YashedP/TravelAmulet) Go-http-client/1.1"
	// Wiki is the one we index.
	Wiki = "enwikivoyage"

	feedStream = "wikimedia.recentchange"

	savePositionEvery = 5 * time.Second
	// The feed carries about 45 events a second. A minute of silence means that
	// the connection is dead.
	feedSilence      = time.Minute
	firstReconnect   = time.Second
	longestReconnect = 2 * time.Minute
	// refusedReconnect is the least we wait after "too many requests" or
	// "forbidden", when the answer names no time.
	refusedReconnect = 5 * time.Minute
	shutdownGrace    = 10 * time.Second
	// resumeOverlap is how far before the last event a new connection starts. The
	// feed resumes by time, and events can share a millisecond or be a little out
	// of order: without this one event in half a million was skipped.
	resumeOverlap = 5 * time.Second
)

var (
	errFeedRefused = errors.New("feed refused the connection")
	errFeedSilent  = errors.New("feed was silent")
)

type producer interface {
	Produce(ctx context.Context, record *kgo.Record, promise func(*kgo.Record, error))
	Flush(ctx context.Context) error
}

type positionStore interface {
	Load(ctx context.Context, stream string) (Position, error)
	Save(ctx context.Context, stream string, position Position) error
}

var (
	_ producer      = (*kgo.Client)(nil)
	_ positionStore = (*PositionStore)(nil)
)

// Reader copies Wikimedia's feed to Kafka over one connection.
//
// It promises at-least-once: the saved position is never ahead of what Kafka
// has acknowledged, so after a crash some events come twice and none are missed.
type Reader struct {
	feedURL   string
	client    *http.Client
	kafka     producer
	positions positionStore
	saveEvery time.Duration
	silence   time.Duration
	backoff   time.Duration

	// current is what was handed to Kafka, and safe is what may be saved.
	current Position
	safe    Position
	savedAt time.Time
	// failed is set when Kafka refused a message for good.
	failed atomic.Pointer[error]

	newestEvent atomic.Int64 // When the newest event happened, in Unix milliseconds.
	metrics     readerMetrics
}

type readerMetrics struct {
	events     metric.Int64Counter
	missed     metric.Int64Counter
	reconnects metric.Int64Counter
}

func NewReader(feedURL string, kafka producer, positions positionStore) *Reader {
	return &Reader{
		feedURL: feedURL,
		// No overall time limit: the reply never ends. Silence is watched instead.
		client:    &http.Client{},
		kafka:     kafka,
		positions: positions,
		saveEvery: savePositionEvery,
		silence:   feedSilence,
		backoff:   firstReconnect,
		metrics: readerMetrics{
			events:     telemetry.Counter("travelamulet.feed.events", "Events read from Wikimedia's feed"),
			missed:     telemetry.Counter("travelamulet.feed.missed", "Offsets of Wikimedia's feed that never arrived"),
			reconnects: telemetry.Counter("travelamulet.feed.reconnects", "Connections to Wikimedia's feed that ended"),
		},
	}
}

// Run reads until ctx ends. It returns an error only when going on would lose
// events; the next start then continues from the saved position.
func (r *Reader) Run(ctx context.Context) error {
	position, err := r.positions.Load(ctx, feedStream)
	if err != nil {
		return fmt.Errorf("find where to continue: %w", err)
	}

	r.current, r.safe = position, position.clone()
	r.savedAt = time.Now()
	r.watchLag()

	slog.InfoContext(ctx, "reading the feed", "resumed", position.EventID != "")

	wait := r.backoff

	for ctx.Err() == nil {
		received, retryAfter, err := r.readConnection(ctx)

		if failure := r.failed.Load(); failure != nil {
			return fmt.Errorf("publish event: %w", *failure)
		}

		if ctx.Err() != nil {
			break
		}

		if received {
			wait = r.backoff
		}

		pause := max(wait, retryAfter)

		r.metrics.reconnects.Add(ctx, 1, metric.WithAttributes(attribute.String("reason", disconnectReason(err))))
		// Wikimedia closes each connection after 15 minutes, so this is usual.
		slog.InfoContext(ctx, "feed connection ended", "reason", disconnectReason(err), "error", err, "retry_in_ms", pause.Milliseconds())

		if !sleep(ctx, pause) {
			break
		}

		wait = min(wait*2, longestReconnect) //nolint:mnd // Doubling.
	}

	return r.stop(ctx)
}

// stop saves the exact position, so a normal restart repeats nothing.
func (r *Reader) stop(ctx context.Context) error {
	ctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), shutdownGrace)
	defer cancel()

	if err := r.flush(ctx); err != nil {
		return err
	}

	if r.current.EventID == "" {
		return nil
	}

	return r.positions.Save(ctx, feedStream, r.current) //nolint:wrapcheck // Says what failed.
}

// readConnection reads one connection until it ends. received says whether it
// brought anything, and retryAfter how long the server asked us to stay away.
func (r *Reader) readConnection(ctx context.Context) (received bool, retryAfter time.Duration, err error) {
	ctx, cancel := context.WithCancelCause(ctx)
	defer cancel(nil)

	silence := time.AfterFunc(r.silence, func() { cancel(errFeedSilent) })
	defer silence.Stop()

	request, err := http.NewRequestWithContext(ctx, http.MethodGet, r.feedURL, nil)
	if err != nil {
		return false, 0, fmt.Errorf("make feed request: %w", err)
	}

	request.Header.Set("Accept", "text/event-stream")
	request.Header.Set("User-Agent", UserAgent)

	if r.current.EventID != "" {
		request.Header.Set("Last-Event-ID", rewind(r.current.EventID, resumeOverlap))
	}

	response, err := r.client.Do(request)
	if err != nil {
		return false, 0, fmt.Errorf("connect to feed: %w", causeOf(ctx, err))
	}

	defer func() { _ = response.Body.Close() }()

	if response.StatusCode != http.StatusOK {
		return false, retryDelay(response, refusedReconnect), fmt.Errorf("%w: %s", errFeedRefused, response.Status)
	}

	scanner := newFeedScanner(response.Body)

	for {
		event, err := scanner.next()
		if err != nil {
			return received, 0, causeOf(ctx, err)
		}

		received = true

		// Waiting for Kafka is not the feed's silence.
		silence.Stop()

		if err := r.handle(ctx, event); err != nil {
			return received, 0, err
		}

		silence.Reset(r.silence)
	}
}

func (r *Reader) handle(ctx context.Context, event feedEvent) error {
	edit, canary, err := parseFeedEvent(event.data, time.Now())

	switch {
	case err != nil:
		// It will be just as unusable the next time, so it does not stop the feed.
		slog.WarnContext(ctx, "feed event skipped", "error", err)
		r.count(ctx, "invalid")
	case canary:
		r.notice(ctx, edit)
		r.count(ctx, "canary")
	default:
		if err := r.publish(ctx, edit); err != nil {
			return err
		}

		r.notice(ctx, edit)
		r.count(ctx, "published")
	}

	if event.id != "" {
		r.current.EventID = event.id
	}

	if time.Since(r.savedAt) < r.saveEvery {
		return nil
	}

	return r.save(ctx)
}

func (r *Reader) publish(ctx context.Context, edit *eventsv1.WikiEdit) error {
	// Four million traces a day would say nothing. A trace begins here only for
	// an article that search might need.
	if edit.GetWiki() == Wiki && edit.GetNamespace() == 0 {
		var span trace.Span

		ctx, span = telemetry.Tracer().Start(ctx, "read edit", trace.WithNewRoot(), trace.WithSpanKind(trace.SpanKindProducer),
			trace.WithAttributes(attribute.String("wiki.title", edit.GetTitle()), attribute.Int64("wiki.revision_id", edit.GetRevisionId())))
		defer span.End()
	}

	record, err := events.NewRecord(ctx, events.TopicWikiEdits, edit.GetWiki()+":"+edit.GetTitle(), edit)
	if err != nil {
		return fmt.Errorf("publish event: %w", err)
	}

	// The record outlives this connection: a new one must not cancel it. When
	// Kafka is away the buffer fills, Produce waits, and we stop reading the feed.
	r.kafka.Produce(context.WithoutCancel(ctx), record, func(_ *kgo.Record, err error) {
		if err != nil {
			r.failed.CompareAndSwap(nil, &err)
		}
	})

	return nil
}

// notice remembers the event's place in the feed and counts what is missing
// before it.
func (r *Reader) notice(ctx context.Context, edit *eventsv1.WikiEdit) {
	topic, offset := edit.GetFeedTopic(), edit.GetFeedOffset()

	last, known := r.current.Offsets[topic]
	if known && offset > last+1 {
		r.metrics.missed.Add(ctx, offset-last-1)
		slog.ErrorContext(ctx, "feed events missed", "count", offset-last-1, "after_offset", last)
	}

	// After a reconnect the feed repeats a few seconds.
	r.current.Offsets[topic] = max(last, offset)
	r.newestEvent.Store(edit.GetEditedAt().AsTime().UnixMilli())
}

func (r *Reader) count(ctx context.Context, outcome string) {
	r.metrics.events.Add(ctx, 1, metric.WithAttributes(attribute.String("outcome", outcome)))
}

// save waits until Kafka has everything up to now, and then saves the position
// of the save before. That one is at least saveEvery old, longer than Kafka
// lets a message wait for the disk, so even a power cut leaves no gap.
func (r *Reader) save(ctx context.Context) error {
	if err := r.flush(ctx); err != nil {
		return err
	}

	if r.safe.EventID != "" {
		if err := r.positions.Save(ctx, feedStream, r.safe); err != nil {
			// Reading goes on: an older position only means more repeats.
			slog.WarnContext(ctx, "feed position not saved", "error", err)
		}
	}

	r.safe = r.current.clone()
	r.savedAt = time.Now()

	return nil
}

func (r *Reader) flush(ctx context.Context) error {
	if err := r.kafka.Flush(ctx); err != nil {
		return fmt.Errorf("wait for Kafka: %w", err)
	}

	if failure := r.failed.Load(); failure != nil {
		return fmt.Errorf("publish event: %w", *failure)
	}

	return nil
}

// watchLag reports how old the newest event is. It is computed when it is
// asked for, so it grows while nothing arrives.
func (r *Reader) watchLag() {
	observeGauge("travelamulet.feed.lag", "Age of the newest event read from Wikimedia's feed", "s", func(observe observer) {
		if newest := r.newestEvent.Load(); newest > 0 {
			observe(time.Since(time.UnixMilli(newest)).Seconds())
		}
	})
}

// rewind moves an event id back in time. An id is a list of the feed's topics,
// each with the timestamp in milliseconds or the offset to continue from. One we
// do not understand is sent back as it came.
func rewind(id string, by time.Duration) string {
	var places []map[string]any

	decoder := json.NewDecoder(strings.NewReader(id))
	decoder.UseNumber()

	if err := decoder.Decode(&places); err != nil {
		return id
	}

	for _, place := range places {
		number, ok := place["timestamp"].(json.Number)
		if !ok {
			continue
		}

		if at, err := number.Int64(); err == nil && at > by.Milliseconds() {
			place["timestamp"] = at - by.Milliseconds()
		}
	}

	rewound, err := json.Marshal(places)
	if err != nil {
		return id
	}

	return string(rewound)
}

func disconnectReason(err error) string {
	switch {
	case errors.Is(err, errFeedRefused):
		return "refused"
	case errors.Is(err, errFeedSilent):
		return "silent"
	default:
		return "closed"
	}
}

// causeOf prefers the reason a context was cancelled for over "canceled".
func causeOf(ctx context.Context, err error) error {
	if cause := context.Cause(ctx); cause != nil {
		return cause //nolint:wrapcheck // Our own reason.
	}

	return err
}

// retryDelay returns the wait a refusing server asks for. least applies when it
// tells us to go away without naming a time.
func retryDelay(response *http.Response, least time.Duration) time.Duration {
	if seconds, err := strconv.Atoi(response.Header.Get("Retry-After")); err == nil && seconds > 0 {
		return time.Duration(seconds) * time.Second
	}

	if response.StatusCode == http.StatusTooManyRequests || response.StatusCode == http.StatusForbidden {
		return least
	}

	return 0
}

// sleep waits, and reports false when ctx ended first.
func sleep(ctx context.Context, duration time.Duration) bool {
	timer := time.NewTimer(duration)
	defer timer.Stop()

	select {
	case <-ctx.Done():
		return false
	case <-timer.C:
		return true
	}
}
