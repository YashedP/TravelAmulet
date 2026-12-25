package repository

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"

	"github.com/jmoiron/sqlx"

	"github.com/YashedP/TravelAmulet/internal/model"
	"github.com/YashedP/TravelAmulet/internal/timestamp"
)

var ErrPlaceNotFound = errors.New("place not found")

// PlaceRow is a place as the loader stored it, with its page address.
type PlaceRow struct {
	ID          string         `db:"id"`
	Slug        string         `db:"slug"`
	Title       string         `db:"title"`
	Kind        string         `db:"kind"`
	URL         string         `db:"url"`
	Country     *string        `db:"country"`
	ParentTitle *string        `db:"parent_title"`
	ParentKind  *string        `db:"parent_kind"`
	RevisionID  int64          `db:"revision_id"`
	RevisedAt   timestamp.Time `db:"revised_at"`
}

// PassageRow is a passage of an article, in the article's order.
type PassageRow struct {
	ID          string `db:"id"`
	SectionPath string `db:"section_path"`
	Text        string `db:"text"`
}

// PlaceName is a place that is only named: a step on the way down to one, or one inside it.
type PlaceName struct {
	Slug  string `db:"slug"`
	Title string `db:"title"`
	Kind  string `db:"kind"`
}

// StoredClimateRow is a place with the climate that the AI service stored for it.
type StoredClimateRow struct {
	ID        string
	Slug      string
	Title     string
	Kind      string
	SpotTitle string
	FirstYear int
	LastYear  int
	Months    []model.ClimateMonth
}

// ChangeRow is one change of an article that search already knows.
type ChangeRow struct {
	ID           int64          `db:"id"`
	Key          string         `db:"change_key"` // "rev:<revision>" or "log:<log id>"
	EditedAt     timestamp.Time `db:"edited_at"`
	BytesChanged *int           `db:"bytes_changed"`
	Section      *string        `db:"section"`
	Note         *string        `db:"note"`
	Slug         string         `db:"slug"`
	Title        string         `db:"title"`
	Kind         string         `db:"kind"`
	// SearchableAt and Bot are nil when nobody knows.
	SearchableAt *timestamp.Time `db:"searchable_at"`
	Bot          *bool           `db:"bot"`
}

// ChangeBoundary is the last change of the page before.
type ChangeBoundary struct {
	EditedAt timestamp.Time
	ID       int64
}

// PlaceRepository reads the places, which the Python loader writes. They exist
// only in PostgreSQL.
// consumeriface:ignore
type PlaceRepository interface {
	BySlug(ctx context.Context, slug string) (*PlaceRow, error)
	ByIDs(ctx context.Context, ids []string) (map[string]*PlaceRow, error)
	Ancestors(ctx context.Context, id string) ([]PlaceName, error)
	Passages(ctx context.Context, id string) ([]PassageRow, error)
	Inside(ctx context.Context, id string, kinds []string, limit int) ([]PlaceName, error)
	StoredClimates(ctx context.Context, ids []string) (map[string]StoredClimateRow, error)
	Changes(ctx context.Context, before *ChangeBoundary, limit int) ([]ChangeRow, error)
	ChangesCompleteSince(ctx context.Context) (*timestamp.Time, error)
}

type placeRepository struct {
	db *sqlx.DB
}

var _ PlaceRepository = (*placeRepository)(nil)

func NewPlaceRepository(db *sqlx.DB) *placeRepository {
	return &placeRepository{db: db}
}

const selectPlaces = `
	SELECT p.id, p.slug, p.title, p.kind, p.url, p.country,
	       parent.title AS parent_title, parent.kind AS parent_kind, v.revision_id, v.revised_at
	FROM places p
	JOIN article_versions v ON v.place_id = p.id
	LEFT JOIN places parent ON parent.id = p.parent_id`

func (r *placeRepository) BySlug(ctx context.Context, slug string) (*PlaceRow, error) {
	var row PlaceRow

	err := r.db.GetContext(ctx, &row, selectPlaces+` WHERE p.slug = $1`, slug)

	switch {
	case errors.Is(err, sql.ErrNoRows):
		return nil, ErrPlaceNotFound
	case err != nil:
		return nil, fmt.Errorf("get place by slug: %w", err)
	}

	return &row, nil
}

func (r *placeRepository) ByIDs(ctx context.Context, ids []string) (map[string]*PlaceRow, error) {
	var rows []*PlaceRow
	if err := r.db.SelectContext(ctx, &rows, selectPlaces+` WHERE p.id = ANY($1)`, ids); err != nil {
		return nil, fmt.Errorf("get places by id: %w", err)
	}

	byID := make(map[string]*PlaceRow, len(rows))
	for _, row := range rows {
		byID[row.ID] = row
	}

	return byID, nil
}

// Ancestors returns the way down to a place, the place itself last.
func (r *placeRepository) Ancestors(ctx context.Context, id string) ([]PlaceName, error) {
	var rows []PlaceName
	if err := r.db.SelectContext(ctx, &rows, `
		WITH RECURSIVE up AS (
			SELECT slug, title, kind, parent_id, 0 AS depth FROM places WHERE id = $1
			UNION ALL
			SELECT p.slug, p.title, p.kind, p.parent_id, up.depth + 1
			FROM places p JOIN up ON p.id = up.parent_id WHERE up.depth < 20
		)
		SELECT slug, title, kind FROM up ORDER BY depth DESC
	`, id); err != nil {
		return nil, fmt.Errorf("get ancestors of place: %w", err)
	}

	return rows, nil
}

// Inside returns the places directly below one: those with a climate first, and
// then those with the most to read.
func (r *placeRepository) Inside(ctx context.Context, id string, kinds []string, limit int) ([]PlaceName, error) {
	var rows []PlaceName
	if err := r.db.SelectContext(ctx, &rows, `
		SELECT p.slug, p.title, p.kind
		FROM places p LEFT JOIN place_climates c ON c.place_id = p.id
		WHERE p.parent_id = $1 AND p.kind = ANY($2)
		ORDER BY c.place_id IS NULL, (SELECT count(*) FROM passages WHERE place_id = p.id) DESC, p.title
		LIMIT $3
	`, id, kinds, limit); err != nil {
		return nil, fmt.Errorf("get places inside place: %w", err)
	}

	return rows, nil
}

func (r *placeRepository) Passages(ctx context.Context, id string) ([]PassageRow, error) {
	var rows []PassageRow
	if err := r.db.SelectContext(ctx, &rows, `
		SELECT id::text AS id, section_path, text FROM passages WHERE place_id = $1 ORDER BY ordinal
	`, id); err != nil {
		return nil, fmt.Errorf("get passages of place: %w", err)
	}

	return rows, nil
}

func (r *placeRepository) StoredClimates(ctx context.Context, ids []string) (map[string]StoredClimateRow, error) {
	rows, err := r.db.QueryContext(ctx, `
		SELECT p.id, p.slug, p.title, p.kind, s.title, c.first_year, c.last_year, c.months::text
		FROM place_climates c
		JOIN places p ON p.id = c.place_id
		JOIN places s ON s.id = c.spot_place_id
		WHERE p.id = ANY($1)
	`, ids)
	if err != nil {
		return nil, fmt.Errorf("get stored climates: %w", err)
	}

	defer func() { _ = rows.Close() }()

	byID := make(map[string]StoredClimateRow, len(ids))

	for rows.Next() {
		var (
			row    StoredClimateRow
			months []byte
		)

		if err := rows.Scan(&row.ID, &row.Slug, &row.Title, &row.Kind, &row.SpotTitle, &row.FirstYear, &row.LastYear, &months); err != nil {
			return nil, fmt.Errorf("scan stored climate: %w", err)
		}

		if err := json.Unmarshal(months, &row.Months); err != nil {
			return nil, fmt.Errorf("decode stored climate: %w", err)
		}

		byID[row.ID] = row
	}

	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("read stored climates: %w", err)
	}

	return byID, nil
}

func (r *placeRepository) Changes(ctx context.Context, before *ChangeBoundary, limit int) ([]ChangeRow, error) {
	// The inner join leaves out deleted articles, and pages that are none.
	const columns = `
		SELECT c.id, c.change_key, c.edited_at, c.bytes_changed, c.section, c.note, p.slug, p.title, p.kind,
		       -- A migration put in the first rows, with one time for everything.
		       CASE WHEN c.read_at <> c.stored_at THEN c.searchable_at END AS searchable_at,
		       -- The notes also tell of edits from before the flag was kept.
		       CASE WHEN c.note LIKE '%#IABot%' THEN TRUE ELSE c.bot END AS bot
		FROM article_changes c JOIN places p ON p.page_id = c.page_id
		WHERE c.searchable_at IS NOT NULL`

	const order = ` ORDER BY c.edited_at DESC, c.id DESC LIMIT `

	var (
		rows []ChangeRow
		err  error
	)

	if before == nil {
		err = r.db.SelectContext(ctx, &rows, columns+order+`$1`, limit)
	} else {
		err = r.db.SelectContext(ctx, &rows,
			columns+` AND (c.edited_at, c.id) < ($1::timestamptz, $2)`+order+`$3`,
			before.EditedAt, before.ID, limit)
	}

	if err != nil {
		return nil, fmt.Errorf("list changes: %w", err)
	}

	return rows, nil
}

// ChangesCompleteSince is when the first change was made that came from the live
// feed. Everything older that we keep was put in by a migration, which gave each
// row one time for reading and storing. The feed's changes always have two.
func (r *placeRepository) ChangesCompleteSince(ctx context.Context) (*timestamp.Time, error) {
	var since timestamp.Time

	err := r.db.GetContext(ctx, &since, `
		SELECT edited_at FROM article_changes WHERE read_at <> stored_at ORDER BY id LIMIT 1`)
	if errors.Is(err, sql.ErrNoRows) {
		return nil, nil //nolint:nilnil // No live change yet is an answer.
	}

	if err != nil {
		return nil, fmt.Errorf("find first live change: %w", err)
	}

	return &since, nil
}
