package service

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"time"

	"github.com/google/uuid"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/metric"

	"github.com/YashedP/TravelAmulet/internal/model"
	"github.com/YashedP/TravelAmulet/internal/repository"
	"github.com/YashedP/TravelAmulet/internal/telemetry"
	"github.com/YashedP/TravelAmulet/internal/timestamp"
)

// ErrAnswerNotWritten reports an answer without a written text. It is not worth a trip.
var ErrAnswerNotWritten = errors.New("answer is not written")

// undoTime is how long a deleted trip can be restored.
const undoTime = 10 * time.Minute

type tripAnswers interface {
	Stored(ctx context.Context, id string) (*repository.StoredAnswer, error)
}

var _ tripAnswers = (*AnswerService)(nil)

// TripService keeps answers for signed-in users, as they were on that day.
type TripService struct {
	trips   repository.TripRepository
	answers tripAnswers
	perUser int
	actions metric.Int64Counter
}

func NewTripService(trips repository.TripRepository, answers tripAnswers, perUser int) *TripService {
	return &TripService{
		trips:   trips,
		answers: answers,
		perUser: perUser,
		actions: telemetry.Counter("travelamulet.trips", "Changes of saved trips"),
	}
}

// tripSummary is what a trip's list entry takes from the answer.
type tripSummary struct {
	Question string            `json:"question"`
	Month    *int              `json:"month"`
	Places   []model.TripPlace `json:"places"`
}

// Save keeps a copy of an answer. It reports false when the user had saved it before.
func (s *TripService) Save(ctx context.Context, userID, answerID string) (*model.TripSummary, bool, error) {
	stored, err := s.answers.Stored(ctx, answerID)
	if err != nil {
		return nil, false, fmt.Errorf("find answer to save: %w", err)
	}

	answer, err := decodeAnswer(stored)
	if err != nil {
		return nil, false, err
	}

	if answer.Mode != model.AnswerModeWritten || answer.Outcome != model.AnswerOutcomeAnswered {
		return nil, false, ErrAnswerNotWritten
	}

	summary, err := json.Marshal(summarize(answer))
	if err != nil {
		return nil, false, fmt.Errorf("encode trip summary: %w", err)
	}

	row, created, err := s.trips.Save(ctx, &repository.TripRow{
		AnswerVersions: stored.AnswerVersions,
		ID:             uuid.NewString(),
		UserID:         userID,
		AnswerID:       answerID,
		Summary:        summary,
		Answer:         stored.Body,
		SavedAt:        timestamp.Now(),
	}, s.perUser)
	if err != nil {
		return nil, false, fmt.Errorf("save trip: %w", err)
	}

	if created {
		s.count(ctx, "save")
	}

	saved, err := tripSummaryOf(row)

	return saved, created, err
}

// List returns a page of trips, newest first.
func (s *TripService) List(ctx context.Context, userID, cursor string, limit int) (*model.TripListResponse, error) {
	var before *repository.TripBoundary

	if cursor != "" {
		at, id, err := decodeTimeCursor(cursor)
		if err != nil {
			return nil, err
		}

		if uuid.Validate(id) != nil {
			return nil, ErrInvalidCursor
		}

		before = &repository.TripBoundary{SavedAt: at, ID: id}
	}

	rows, err := s.trips.List(ctx, userID, before, limit+1)
	if err != nil {
		return nil, fmt.Errorf("list trips: %w", err)
	}

	page := &model.TripListResponse{Items: []model.TripSummary{}}

	if len(rows) > limit {
		rows = rows[:limit]
		next := encodeTimeCursor(rows[limit-1].SavedAt, rows[limit-1].ID)
		page.NextCursor = &next
	}

	for _, row := range rows {
		summary, err := tripSummaryOf(row)
		if err != nil {
			return nil, err
		}

		page.Items = append(page.Items, *summary)
	}

	return page, nil
}

// ByID returns a trip with its answer.
func (s *TripService) ByID(ctx context.Context, userID, id string) (*model.Trip, error) {
	row, err := s.trips.ByID(ctx, userID, id)
	if err != nil {
		return nil, fmt.Errorf("find trip: %w", err)
	}

	return &model.Trip{ID: row.ID, SavedAt: row.SavedAt, Name: row.Name, Answer: row.Answer}, nil
}

// Rename gives a trip a name. Nil takes it away.
func (s *TripService) Rename(ctx context.Context, userID, id string, name *string) (*model.TripSummary, error) {
	row, err := s.trips.Rename(ctx, userID, id, name)
	if err != nil {
		return nil, fmt.Errorf("rename trip: %w", err)
	}

	s.count(ctx, "rename")

	return tripSummaryOf(row)
}

func (s *TripService) Delete(ctx context.Context, userID, id string) error {
	if err := s.trips.Delete(ctx, userID, id, timestamp.Now()); err != nil {
		return fmt.Errorf("delete trip: %w", err)
	}

	s.count(ctx, "delete")

	return nil
}

// Restore undoes a recent delete.
func (s *TripService) Restore(ctx context.Context, userID, id string) (*model.TripSummary, error) {
	row, err := s.trips.Restore(ctx, userID, id, timestamp.Now().Add(-undoTime), s.perUser)
	if err != nil {
		return nil, fmt.Errorf("restore trip: %w", err)
	}

	s.count(ctx, "restore")

	return tripSummaryOf(row)
}

func (s *TripService) count(ctx context.Context, action string) {
	s.actions.Add(ctx, 1, metric.WithAttributes(attribute.String("action", action)))
}

func summarize(answer *model.Answer) tripSummary {
	summary := tripSummary{Question: answer.Question, Month: answer.Month, Places: []model.TripPlace{}}

	for _, ranked := range answer.Places {
		place := model.TripPlace{ID: ranked.Place.ID, Name: ranked.Place.Name}
		if climate := ranked.Place.Climate; answer.Month != nil && climate != nil {
			place.HighC = &climate.Months[*answer.Month-1].HighC
		}

		summary.Places = append(summary.Places, place)
	}

	return summary
}

func tripSummaryOf(row *repository.TripRow) (*model.TripSummary, error) {
	var summary tripSummary
	if err := json.Unmarshal(row.Summary, &summary); err != nil {
		return nil, fmt.Errorf("decode trip summary: %w", err)
	}

	return &model.TripSummary{
		ID:       row.ID,
		SavedAt:  row.SavedAt,
		AnswerID: row.AnswerID,
		Name:     row.Name,
		Question: summary.Question,
		Month:    summary.Month,
		Places:   summary.Places,
	}, nil
}
