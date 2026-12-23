package repository

import (
	"context"
	"database/sql"
	"errors"
	"fmt"

	"github.com/jmoiron/sqlx"

	"github.com/YashedP/TravelAmulet/internal/model"
	"github.com/YashedP/TravelAmulet/internal/timestamp"
)

var (
	ErrTripNotFound = errors.New("trip not found")
	ErrTooManyTrips = errors.New("too many trips")
)

// TripRow is a saved trip. Summary and Answer are JSON. Answer is empty in lists.
type TripRow struct {
	model.AnswerVersions

	ID       string         `db:"id"`
	UserID   string         `db:"user_id"`
	AnswerID string         `db:"answer_id"`
	Name     *string        `db:"name"`
	Summary  []byte         `db:"summary"`
	Answer   []byte         `db:"answer"`
	SavedAt  timestamp.Time `db:"saved_at"`
}

// TripBoundary is the last trip of the page before.
type TripBoundary struct {
	SavedAt timestamp.Time
	ID      string
}

// TripRepository keeps saved trips. Every call names the owner, and a trip of
// somebody else is ErrTripNotFound.
// consumeriface:ignore
type TripRepository interface {
	// Save stores a trip unless the owner has one with the same answer. It
	// returns the stored trip and whether it is new.
	Save(ctx context.Context, trip *TripRow, limit int) (*TripRow, bool, error)
	List(ctx context.Context, userID string, before *TripBoundary, limit int) ([]*TripRow, error)
	ByID(ctx context.Context, userID, id string) (*TripRow, error)
	Rename(ctx context.Context, userID, id string, name *string) (*TripRow, error)
	Delete(ctx context.Context, userID, id string, now timestamp.Time) error
	// Restore brings back a trip deleted at or after since.
	Restore(ctx context.Context, userID, id string, since timestamp.Time, limit int) (*TripRow, error)
	PurgeDeleted(ctx context.Context, before timestamp.Time) (int64, error)
}

type tripRepository struct {
	db *sqlx.DB
}

var _ TripRepository = (*tripRepository)(nil)

func NewTripRepository(db *sqlx.DB) *tripRepository {
	return &tripRepository{db: db}
}

const tripSummaryColumns = "id, user_id, answer_id, name, summary::text AS summary, saved_at"

func (r *tripRepository) Save(ctx context.Context, trip *TripRow, limit int) (*TripRow, bool, error) {
	var (
		saved   *TripRow
		created bool
	)

	err := r.inOwnersTurn(ctx, trip.UserID, func(tx *sqlx.Tx) error {
		existing, err := oneTrip(ctx, tx, `
			SELECT `+tripSummaryColumns+` FROM trips
			WHERE user_id = $1 AND answer_id = $2 AND deleted_at IS NULL
		`, trip.UserID, trip.AnswerID)
		if err == nil {
			saved = existing

			return nil
		}

		if !errors.Is(err, ErrTripNotFound) {
			return err
		}

		if err := checkTripCount(ctx, tx, trip.UserID, limit); err != nil {
			return err
		}

		created = true
		// The conflict is a deleted trip that the cleanup has not removed yet.
		saved, err = oneTrip(ctx, tx, `
			INSERT INTO trips (id, user_id, answer_id, summary, answer, prompt_version, model, index_version, saved_at)
			VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
			ON CONFLICT (user_id, answer_id) DO UPDATE
			SET deleted_at = NULL, name = NULL, saved_at = excluded.saved_at
			RETURNING `+tripSummaryColumns,
			trip.ID, trip.UserID, trip.AnswerID, string(trip.Summary), string(trip.Answer),
			trip.Prompt, trip.Model, trip.Index, trip.SavedAt)

		return err
	})
	if err != nil {
		return nil, false, err
	}

	return saved, created, nil
}

func (r *tripRepository) List(ctx context.Context, userID string, before *TripBoundary, limit int) ([]*TripRow, error) {
	const where = `SELECT ` + tripSummaryColumns + ` FROM trips WHERE user_id = $1 AND deleted_at IS NULL`

	const order = ` ORDER BY saved_at DESC, id DESC LIMIT `

	var (
		rows []*TripRow
		err  error
	)

	if before == nil {
		err = r.db.SelectContext(ctx, &rows, where+order+`$2`, userID, limit)
	} else {
		err = r.db.SelectContext(ctx, &rows,
			where+` AND (saved_at, id) < ($2::timestamptz, $3)`+order+`$4`,
			userID, before.SavedAt, before.ID, limit)
	}

	if err != nil {
		return nil, fmt.Errorf("list trips: %w", err)
	}

	return rows, nil
}

func (r *tripRepository) ByID(ctx context.Context, userID, id string) (*TripRow, error) {
	return oneTrip(ctx, r.db, `
		SELECT `+tripSummaryColumns+`, answer::text AS answer FROM trips
		WHERE id = $1 AND user_id = $2 AND deleted_at IS NULL
	`, id, userID)
}

func (r *tripRepository) Rename(ctx context.Context, userID, id string, name *string) (*TripRow, error) {
	return oneTrip(ctx, r.db, `
		UPDATE trips SET name = $3 WHERE id = $1 AND user_id = $2 AND deleted_at IS NULL
		RETURNING `+tripSummaryColumns, id, userID, name)
}

func (r *tripRepository) Delete(ctx context.Context, userID, id string, now timestamp.Time) error {
	count, err := deleteRows(ctx, r.db, "trip", `
		UPDATE trips SET deleted_at = $3 WHERE id = $1 AND user_id = $2 AND deleted_at IS NULL
	`, id, userID, now)
	if err != nil {
		return err
	}

	if count == 0 {
		return ErrTripNotFound
	}

	return nil
}

func (r *tripRepository) Restore(ctx context.Context, userID, id string, since timestamp.Time, limit int) (*TripRow, error) {
	var restored *TripRow

	err := r.inOwnersTurn(ctx, userID, func(tx *sqlx.Tx) error {
		// A second press of Undo finds the trip there already.
		existing, err := oneTrip(ctx, tx, `
			SELECT `+tripSummaryColumns+` FROM trips WHERE id = $1 AND user_id = $2 AND deleted_at IS NULL
		`, id, userID)
		if err == nil {
			restored = existing

			return nil
		}

		if !errors.Is(err, ErrTripNotFound) {
			return err
		}

		if err := checkTripCount(ctx, tx, userID, limit); err != nil {
			return err
		}

		restored, err = oneTrip(ctx, tx, `
			UPDATE trips SET deleted_at = NULL WHERE id = $1 AND user_id = $2 AND deleted_at >= $3
			RETURNING `+tripSummaryColumns, id, userID, since)

		return err
	})
	if err != nil {
		return nil, err
	}

	return restored, nil
}

func (r *tripRepository) PurgeDeleted(ctx context.Context, before timestamp.Time) (int64, error) {
	return deleteRows(ctx, r.db, "deleted trips", `DELETE FROM trips WHERE deleted_at < $1`, before)
}

// inOwnersTurn runs work in a transaction that waits for the owner's other
// saves, so two at once cannot both take the last free place.
func (r *tripRepository) inOwnersTurn(ctx context.Context, userID string, work func(tx *sqlx.Tx) error) error {
	tx, err := r.db.BeginTxx(ctx, nil)
	if err != nil {
		return fmt.Errorf("begin trip transaction: %w", err)
	}

	defer func() { _ = tx.Rollback() }()

	if _, err := tx.ExecContext(ctx, `SELECT pg_advisory_xact_lock(hashtextextended('trips:' || $1, 0))`, userID); err != nil {
		return fmt.Errorf("lock trips of user: %w", err)
	}

	if err := work(tx); err != nil {
		return err
	}

	if err := tx.Commit(); err != nil {
		return fmt.Errorf("commit trip transaction: %w", err)
	}

	return nil
}

func checkTripCount(ctx context.Context, tx *sqlx.Tx, userID string, limit int) error {
	var count int
	if err := tx.GetContext(ctx, &count, `SELECT COUNT(*) FROM trips WHERE user_id = $1 AND deleted_at IS NULL`, userID); err != nil {
		return fmt.Errorf("count trips: %w", err)
	}

	if count >= limit {
		return ErrTooManyTrips
	}

	return nil
}

func oneTrip(ctx context.Context, db sqlx.QueryerContext, query string, args ...any) (*TripRow, error) {
	var row TripRow

	err := sqlx.GetContext(ctx, db, &row, query, args...)

	switch {
	case errors.Is(err, sql.ErrNoRows):
		return nil, ErrTripNotFound
	case err != nil:
		return nil, fmt.Errorf("read trip: %w", err)
	}

	return &row, nil
}
