package service

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"time"

	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/metric"

	"github.com/YashedP/TravelAmulet/internal/model"
	"github.com/YashedP/TravelAmulet/internal/repository"
	"github.com/YashedP/TravelAmulet/internal/telemetry"
	"github.com/YashedP/TravelAmulet/internal/timestamp"
)

const (
	exampleJob = "example answer"
	// exampleTick is how often a copy of the API looks whether an example is due.
	exampleTick = 10 * time.Minute
	exampleAge  = 24 * time.Hour
	exampleSoon = time.Hour
	// examplePlaces must have something to show: a sentence of the guide or a claim.
	examplePlaces = 3
	// exampleTooOld is when a lesser answer is better than an old one.
	exampleTooOld = 7 * 24 * time.Hour
)

// exampleQuestions are tried in this order. Search answers each of them well,
// which was checked by hand, and the website suggests them too.
func exampleQuestions() []string {
	return []string{
		"Learning to surf in Central America in July",
		"Small towns in Japan with hot springs",
		"Vineyards you can visit by bicycle",
	}
}

// discard is the sink of an answer that nobody waits for.
type discard struct{}

func (discard) Send(string, any) error { return nil }

// Example returns the answer on the home page, or repository.ErrAnswerNotFound.
func (s *AnswerService) Example(ctx context.Context) (*model.ExampleAnswer, error) {
	stored, err := s.answers.Example(ctx)
	if err != nil {
		return nil, fmt.Errorf("find example answer: %w", err)
	}

	kept, err := keptAnswer(stored)
	if err != nil {
		return nil, err
	}

	return &model.ExampleAnswer{KeptAnswer: *kept, GeneratedAt: stored.CreatedAt}, nil
}

// ExampleRefresh makes the answer on the home page anew each day. It asks as
// a visitor does, outside of all visitors' limits. A written one counts once
// against the AI service's daily budget.
type ExampleRefresh struct {
	service *AnswerService
	results metric.Int64Counter
}

func NewExampleRefresh(answers *AnswerService) *ExampleRefresh {
	return &ExampleRefresh{
		service: answers,
		results: telemetry.Counter("travelamulet.answer.example", "Tries to make the home page's answer, by result"),
	}
}

// Run looks now and then every few minutes whether an example is due, until ctx ends.
func (e *ExampleRefresh) Run(ctx context.Context) {
	ticker := time.NewTicker(exampleTick)
	defer ticker.Stop()

	for {
		if err := telemetry.RunJob(ctx, exampleJob, e.once); err != nil && ctx.Err() == nil {
			slog.WarnContext(ctx, "example answer not refreshed", "error", err)
		}

		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
		}
	}
}

// Refresh makes a new example when one is due, and reports whether it was. Of
// several copies of the API only one does. The old example stays unless the new one is good.
func (e *ExampleRefresh) Refresh(ctx context.Context) (bool, error) {
	answers := e.service.answers
	now := timestamp.Now()

	due, err := answers.ClaimExample(ctx, now, now.Add(exampleTick))
	if err != nil {
		return false, fmt.Errorf("claim example: %w", err)
	}

	if !due {
		return false, nil
	}

	pinned, err := e.service.Example(ctx)
	if err != nil && !errors.Is(err, repository.ErrAnswerNotFound) {
		return true, err
	}

	result, next := e.replace(ctx, pinned, now)
	e.results.Add(ctx, 1, metric.WithAttributes(attribute.String("result", result)))

	if next.IsZero() {
		return true, nil
	}

	if err := answers.PostponeExample(ctx, next); err != nil {
		return true, fmt.Errorf("postpone example: %w", err)
	}

	return true, nil
}

func (e *ExampleRefresh) once(ctx context.Context, job *telemetry.Job) error {
	made, err := e.Refresh(ctx)
	if !made && err == nil {
		job.Idle()
	}

	return err
}

// replace tries the questions until one gives a good answer. It returns when to
// try again, or zero for the next look.
func (e *ExampleRefresh) replace(ctx context.Context, pinned *model.ExampleAnswer, now timestamp.Time) (string, timestamp.Time) {
	for _, question := range exampleQuestions() {
		work := e.service.newWork(question, questionKey(question), true, now.Time, discard{})
		work.unattended = true

		if err := work.run(ctx); err != nil {
			// The AI service is away, so the other questions would fail as well.
			slog.WarnContext(ctx, "example answer failed", "error", err)

			break
		}

		if goodExample(&work.answer) && !lesser(work, pinned, now) {
			next := now.Add(exampleAge)
			if !work.complete {
				next = now.Add(exampleSoon)
			}

			if err := e.service.answers.PinExample(ctx, work.answer.ID, next); err != nil {
				slog.WarnContext(ctx, "example answer not pinned", "error", err)

				break
			}

			return "replaced", timestamp.Time{}
		}

		if work.usedModel {
			// One written answer a day is what the example may cost.
			return "kept", now.Add(exampleAge)
		}
	}

	if pinned == nil {
		return "none", timestamp.Time{}
	}

	return "kept", now.Add(exampleSoon)
}

// lesser reports an answer that would be a step back: search results in place of
// a written answer, or one without a climate that will be there in an hour.
func lesser(work *answerWork, pinned *model.ExampleAnswer, now timestamp.Time) bool {
	if pinned == nil || now.Sub(pinned.GeneratedAt.Time) > exampleTooOld {
		return false
	}

	return !work.complete || pinned.Mode == model.AnswerModeWritten && work.answer.Mode != model.AnswerModeWritten
}

// goodExample reports whether enough places have something to show.
func goodExample(answer *model.Answer) bool {
	if answer.Outcome != model.AnswerOutcomeAnswered {
		return false
	}

	claimed := map[string]bool{}
	for _, claim := range answer.Claims {
		claimed[claim.PlaceID] = true
	}

	found := 0

	for _, place := range answer.Places {
		if claimed[place.Place.ID] || answer.Mode == model.AnswerModeSearchOnly && quoted(place.Matches) {
			found++
		}
	}

	return found >= examplePlaces
}

func quoted(matches []model.Match) bool {
	for _, match := range matches {
		if match.Quote != nil {
			return true
		}
	}

	return false
}
