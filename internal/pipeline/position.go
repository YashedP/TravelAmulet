package pipeline

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"maps"

	"github.com/jmoiron/sqlx"
)

// Position is a place in a feed.
type Position struct {
	// EventID is the feed's own id of the last event read. It is opaque: we only
	// send it back.
	EventID string
	// Offsets is the last offset read of each of the feed's own topics.
	Offsets map[string]int64
}

func (p Position) clone() Position {
	return Position{EventID: p.EventID, Offsets: maps.Clone(p.Offsets)}
}

// PositionStore keeps positions in the database.
type PositionStore struct {
	db *sqlx.DB
}

func NewPositionStore(db *sqlx.DB) *PositionStore {
	return &PositionStore{db: db}
}

// Load returns a stream's position, or an empty one when it was never read.
func (s *PositionStore) Load(ctx context.Context, stream string) (Position, error) {
	var row struct {
		EventID string `db:"event_id"`
		Offsets []byte `db:"offsets"`
	}

	position := Position{Offsets: map[string]int64{}}

	err := s.db.GetContext(ctx, &row, `SELECT event_id, offsets FROM stream_positions WHERE stream = $1`, stream)
	if errors.Is(err, sql.ErrNoRows) {
		return position, nil
	}

	if err != nil {
		return position, fmt.Errorf("load stream position: %w", err)
	}

	position.EventID = row.EventID
	if err := json.Unmarshal(row.Offsets, &position.Offsets); err != nil {
		return position, fmt.Errorf("decode stream position: %w", err)
	}

	return position, nil
}

// Save replaces a stream's position.
func (s *PositionStore) Save(ctx context.Context, stream string, position Position) error {
	offsets, err := json.Marshal(position.Offsets)
	if err != nil {
		return fmt.Errorf("encode stream position: %w", err)
	}

	_, err = s.db.ExecContext(ctx, `
		INSERT INTO stream_positions (stream, event_id, offsets, saved_at)
		VALUES ($1, $2, $3::jsonb, clock_timestamp())
		ON CONFLICT (stream) DO UPDATE SET
			event_id = excluded.event_id, offsets = excluded.offsets, saved_at = excluded.saved_at
	`, stream, position.EventID, string(offsets))
	if err != nil {
		return fmt.Errorf("save stream position: %w", err)
	}

	return nil
}
