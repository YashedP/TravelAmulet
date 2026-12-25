package service

import (
	"context"
	"errors"
	"time"

	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/metric"

	"github.com/YashedP/TravelAmulet/internal/model"
	"github.com/YashedP/TravelAmulet/internal/telemetry"
)

const (
	cacheHit  = "hit"
	cacheMiss = "miss"

	noLabel          = "none"
	outcomeFailed    = "failed"
	outcomeCancelled = "cancelled"

	// failureTimeout is also what the AI service calls it.
	failureTimeout = "timeout"
)

type answerResult struct {
	answer *model.Answer
	cache  string
}

func (r *answerResult) outcome(err error) string {
	switch {
	case errors.Is(err, errClientGone):
		return outcomeCancelled
	case err != nil:
		return outcomeFailed
	default:
		return string(r.answer.Outcome)
	}
}

// failure says why a question failed, for the metric.
func failure(err error) string {
	switch {
	case err == nil, errors.Is(err, errClientGone):
		return noLabel
	case errors.Is(err, ErrSearchTimeout):
		return failureTimeout
	case errors.Is(err, ErrSearchUnavailable):
		return "search_unavailable"
	default:
		return "internal"
	}
}

func (r *answerResult) mode() string {
	if r.answer.Mode == "" {
		return noLabel
	}

	return string(r.answer.Mode)
}

func (r *answerResult) reason() string {
	if r.answer.Reason == nil {
		return noLabel
	}

	return string(*r.answer.Reason)
}

// answerMetrics counts answers. Every label value is from a short fixed list.
type answerMetrics struct {
	answers    metric.Int64Counter
	cache      metric.Int64Counter
	limits     metric.Int64Counter
	duration   metric.Float64Histogram
	places     metric.Float64Histogram
	candidates metric.Float64Histogram
	// first is what the reliability target counts: whichever of the two came first.
	first metric.Float64Histogram
}

func newAnswerMetrics() answerMetrics {
	seconds := []float64{0.05, 0.1, 0.25, 0.5, 1, 2, 3, 5, 8, 13, 20, 30, 45, 60, 90}

	return answerMetrics{
		answers:    telemetry.Counter("travelamulet.answers", "Questions asked, by how the answer ended"),
		cache:      telemetry.Counter("travelamulet.answer.cache", "Lookups in the answer cache"),
		limits:     telemetry.Counter("travelamulet.answer.limited", "Questions over a visitor's limit"),
		duration:   telemetry.Histogram("travelamulet.answer.duration", "Time until an answer is complete", "s", seconds...),
		places:     telemetry.Histogram("travelamulet.answer.time_to_places", "Time until the places are sent", "s", seconds...),
		candidates: telemetry.Histogram("travelamulet.answer.time_to_candidates", "Time until the places that the model has yet to choose from are sent", "s", seconds...),
		first:      telemetry.Histogram("travelamulet.answer.time_to_first_places", "Time until a visitor has any places to read", "s", seconds...),
	}
}

func (m *answerMetrics) finished(ctx context.Context, result answerResult, err error, duration time.Duration) {
	m.cache.Add(ctx, 1, metric.WithAttributes(attribute.String("result", result.cache)))

	labels := metric.WithAttributes(
		attribute.String("mode", result.mode()),
		attribute.String("outcome", result.outcome(err)),
		attribute.String("reason", result.reason()),
		attribute.String("cache", result.cache),
		attribute.String("failure", failure(err)),
		attribute.Bool("partial", result.answer.Partial),
	)
	m.answers.Add(ctx, 1, labels)
	m.duration.Record(ctx, duration.Seconds(), labels)
}

func (m *answerMetrics) limited(ctx context.Context, limit string) {
	m.limits.Add(ctx, 1, metric.WithAttributes(attribute.String("limit", limit)))
}
