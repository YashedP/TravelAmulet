package service

import (
	"context"
	"errors"
	"log/slog"
	"time"

	"go.opentelemetry.io/otel/attribute"

	"github.com/YashedP/TravelAmulet/internal/repository"
	"github.com/YashedP/TravelAmulet/internal/telemetry"
	"github.com/YashedP/TravelAmulet/internal/timestamp"
)

const (
	travelCleanupJob      = "travel cleanup"
	travelCleanupInterval = time.Hour
	travelCleanupTimeout  = time.Minute
)

// TravelCleanup deletes old answers, counters, and deleted trips. Several
// copies of the API may run it at once: each deletes what is left.
type TravelCleanup struct {
	retention time.Duration

	answers repository.AnswerRepository
	limits  repository.AskLimitRepository
	trips   repository.TripRepository
}

func NewTravelCleanup(answers repository.AnswerRepository, limits repository.AskLimitRepository, trips repository.TripRepository, retention time.Duration) *TravelCleanup {
	return &TravelCleanup{retention: retention, answers: answers, limits: limits, trips: trips}
}

// Run cleans up now and then every hour, until ctx ends.
func (c *TravelCleanup) Run(ctx context.Context) {
	ticker := time.NewTicker(travelCleanupInterval)
	defer ticker.Stop()

	for {
		if err := telemetry.RunJob(ctx, travelCleanupJob, c.once); err != nil && ctx.Err() == nil {
			slog.ErrorContext(ctx, "travel cleanup failed", "error", err)
		}

		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
		}
	}
}

func (c *TravelCleanup) once(ctx context.Context, job *telemetry.Job) error {
	ctx, cancel := context.WithTimeout(ctx, travelCleanupTimeout)
	defer cancel()

	now := timestamp.Now()

	// First the home page's answer, so that it does not go even after days without
	// a cleanup. The extra hour is until the next one.
	var answers int64

	answersErr := c.answers.KeepExample(ctx, now.Add(c.retention+travelCleanupInterval))
	if answersErr == nil {
		answers, answersErr = c.answers.DeleteExpired(ctx, now)
	}

	// Yesterday stays, for a copy whose clock is behind at midnight.
	limits, limitsErr := c.limits.DeleteExpired(ctx, now.AddDate(0, 0, -1))
	trips, tripsErr := c.trips.PurgeDeleted(ctx, now.Add(-undoTime))

	job.SetAttributes(
		attribute.Int64("cleanup.answers_deleted", answers),
		attribute.Int64("cleanup.limits_deleted", limits),
		attribute.Int64("cleanup.trips_deleted", trips),
	)

	if answers+limits+trips == 0 {
		job.Idle()
	}

	return errors.Join(answersErr, limitsErr, tripsErr)
}
