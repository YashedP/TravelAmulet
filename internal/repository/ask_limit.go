package repository

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"time"

	"github.com/jmoiron/sqlx"
)

// AskLimitRepository counts what each visitor asks. The counters are in the
// database, so every copy of the API counts together.
// consumeriface:ignore
type AskLimitRepository interface {
	// Take counts one question. Over the limit it counts nothing and returns
	// how long to wait, which is never zero then.
	Take(ctx context.Context, visitor []byte, limit int, window time.Duration) (time.Duration, error)
	// Return takes one question back, at most once every window/limit, and
	// reports whether it did.
	Return(ctx context.Context, visitor []byte, limit int, window time.Duration) (bool, error)
	// TakeWritten counts one written answer on a day, unless limit are counted.
	TakeWritten(ctx context.Context, visitor []byte, day time.Time, limit int) (bool, error)
	// ReturnWritten takes one written answer back.
	ReturnWritten(ctx context.Context, visitor []byte, day time.Time) error
	DeleteExpired(ctx context.Context, before time.Time) (int64, error)
}

type askLimitRepository struct {
	db *sqlx.DB
}

var _ AskLimitRepository = (*askLimitRepository)(nil)

func NewAskLimitRepository(db *sqlx.DB) *askLimitRepository {
	return &askLimitRepository{db: db}
}

// Take uses one row and one time per visitor: when the whole allowance is free
// again. Each question moves it by window/limit, and it may be at most one
// window ahead. A visitor can so ask limit questions at once and then one every
// window/limit. The row's lock makes questions that arrive together take turns.
func (r *askLimitRepository) Take(ctx context.Context, visitor []byte, limit int, window time.Duration) (time.Duration, error) {
	step := (window / time.Duration(limit)).Seconds()

	var taken bool

	err := r.db.GetContext(ctx, &taken, `
		INSERT INTO ask_rate_limits AS l (visitor, busy_until)
		VALUES ($1, clock_timestamp() + make_interval(secs => $2))
		ON CONFLICT (visitor) DO UPDATE
		SET busy_until = GREATEST(l.busy_until, clock_timestamp()) + make_interval(secs => $2)
		WHERE GREATEST(l.busy_until, clock_timestamp()) + make_interval(secs => $2)
		      <= clock_timestamp() + make_interval(secs => $3)
		RETURNING TRUE
	`, visitor, step, window.Seconds())
	if err == nil {
		return 0, nil
	}

	if !errors.Is(err, sql.ErrNoRows) {
		return 0, fmt.Errorf("count question: %w", err)
	}

	var seconds float64

	err = r.db.GetContext(ctx, &seconds, `
		SELECT EXTRACT(EPOCH FROM busy_until + make_interval(secs => $2) - make_interval(secs => $3)
		                          - clock_timestamp())::float8
		FROM ask_rate_limits WHERE visitor = $1
	`, visitor, step, window.Seconds())
	if err != nil && !errors.Is(err, sql.ErrNoRows) {
		return 0, fmt.Errorf("read wait for next question: %w", err)
	}

	return max(time.Duration(seconds*float64(time.Second)), time.Millisecond), nil
}

// Return lets a visitor ask again after a failure of ours. Only one question
// comes back in the time in which one becomes free anyway, so a question that
// always fails can be asked twice as often as others and not without end.
func (r *askLimitRepository) Return(ctx context.Context, visitor []byte, limit int, window time.Duration) (bool, error) {
	var returned bool

	err := r.db.GetContext(ctx, &returned, `
		UPDATE ask_rate_limits
		SET busy_until = busy_until - make_interval(secs => $2), returned_at = clock_timestamp()
		WHERE visitor = $1
		  AND (returned_at IS NULL OR returned_at <= clock_timestamp() - make_interval(secs => $2))
		RETURNING TRUE
	`, visitor, (window / time.Duration(limit)).Seconds())

	switch {
	case errors.Is(err, sql.ErrNoRows):
		return false, nil
	case err != nil:
		return false, fmt.Errorf("return question: %w", err)
	}

	return returned, nil
}

func (r *askLimitRepository) TakeWritten(ctx context.Context, visitor []byte, day time.Time, limit int) (bool, error) {
	var taken bool

	err := r.db.GetContext(ctx, &taken, `
		INSERT INTO visitor_answers AS a (day, visitor, written) VALUES ($1::date, $2, 1)
		ON CONFLICT (day, visitor) DO UPDATE SET written = a.written + 1 WHERE a.written < $3
		RETURNING TRUE
	`, day.UTC().Format(time.DateOnly), visitor, limit)

	switch {
	case errors.Is(err, sql.ErrNoRows):
		return false, nil
	case err != nil:
		return false, fmt.Errorf("count written answer: %w", err)
	}

	return taken, nil
}

func (r *askLimitRepository) ReturnWritten(ctx context.Context, visitor []byte, day time.Time) error {
	if _, err := r.db.ExecContext(ctx, `
		UPDATE visitor_answers SET written = written - 1
		WHERE day = $1::date AND visitor = $2 AND written > 0
	`, day.UTC().Format(time.DateOnly), visitor); err != nil {
		return fmt.Errorf("return written answer: %w", err)
	}

	return nil
}

func (r *askLimitRepository) DeleteExpired(ctx context.Context, before time.Time) (int64, error) {
	limits, err := deleteRows(ctx, r.db, "question limits",
		`DELETE FROM ask_rate_limits WHERE busy_until < clock_timestamp()`)
	if err != nil {
		return limits, err
	}

	days, err := deleteRows(ctx, r.db, "visitor days",
		`DELETE FROM visitor_answers WHERE day < $1::date`, before.UTC().Format(time.DateOnly))

	return limits + days, err
}
