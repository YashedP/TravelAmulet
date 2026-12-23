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

var ErrAnswerNotFound = errors.New("answer not found")

// StoredAnswer is a finished answer. Body is the JSON of a model.Answer.
type StoredAnswer struct {
	model.AnswerVersions

	ID          string         `db:"id"`
	QuestionKey []byte         `db:"question_key"`
	Cacheable   bool           `db:"cacheable"`
	Body        []byte         `db:"body"`
	CreatedAt   timestamp.Time `db:"created_at"`
	ExpiresAt   timestamp.Time `db:"expires_at"`
}

// CacheQuery asks for an answer to the same question that the same prompt and
// model wrote. The index version is the one that is active now.
type CacheQuery struct {
	QuestionKey []byte
	Prompt      string
	Model       string
	CreatedFrom timestamp.Time
	Now         timestamp.Time
}

// AnswerRepository keeps finished answers. The cache is the same rows.
// consumeriface:ignore
type AnswerRepository interface {
	Save(ctx context.Context, answer *StoredAnswer) error
	ByID(ctx context.Context, id string, now timestamp.Time) (*StoredAnswer, error)
	Cached(ctx context.Context, query CacheQuery) (*StoredAnswer, error)
	DeleteExpired(ctx context.Context, now timestamp.Time) (int64, error)
}

type answerRepository struct {
	db *sqlx.DB
}

var _ AnswerRepository = (*answerRepository)(nil)

func NewAnswerRepository(db *sqlx.DB) *answerRepository {
	return &answerRepository{db: db}
}

const answerColumns = "id, question_key, cacheable, prompt_version, model, index_version, body::text AS body, created_at, expires_at"

func (r *answerRepository) Save(ctx context.Context, answer *StoredAnswer) error {
	if _, err := r.db.ExecContext(ctx, `
		INSERT INTO answers (id, question_key, cacheable, prompt_version, model, index_version, body, created_at, expires_at)
		VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
	`, answer.ID, answer.QuestionKey, answer.Cacheable, answer.Prompt, answer.Model, answer.Index,
		string(answer.Body), answer.CreatedAt, answer.ExpiresAt); err != nil {
		return fmt.Errorf("save answer: %w", err)
	}

	return nil
}

func (r *answerRepository) ByID(ctx context.Context, id string, now timestamp.Time) (*StoredAnswer, error) {
	return r.one(ctx, "get answer", `SELECT `+answerColumns+` FROM answers WHERE id = $1 AND expires_at > $2`, id, now)
}

func (r *answerRepository) Cached(ctx context.Context, query CacheQuery) (*StoredAnswer, error) {
	return r.one(ctx, "get cached answer", `
		SELECT `+answerColumns+` FROM answers
		WHERE cacheable AND question_key = $1 AND created_at >= $2 AND expires_at > $3
		  AND prompt_version = $4 AND model = $5
		  AND index_version = (SELECT id FROM index_versions WHERE status = 'active')
		ORDER BY created_at DESC LIMIT 1
	`, query.QuestionKey, query.CreatedFrom, query.Now, query.Prompt, query.Model)
}

func (r *answerRepository) DeleteExpired(ctx context.Context, now timestamp.Time) (int64, error) {
	return deleteRows(ctx, r.db, "expired answers", `DELETE FROM answers WHERE expires_at <= $1`, now)
}

func (r *answerRepository) one(ctx context.Context, what, query string, args ...any) (*StoredAnswer, error) {
	var answer StoredAnswer

	err := r.db.GetContext(ctx, &answer, query, args...)

	switch {
	case errors.Is(err, sql.ErrNoRows):
		return nil, ErrAnswerNotFound
	case err != nil:
		return nil, fmt.Errorf("%s: %w", what, err)
	}

	return &answer, nil
}

func deleteRows(ctx context.Context, db *sqlx.DB, what, query string, args ...any) (int64, error) {
	result, err := db.ExecContext(ctx, query, args...)
	if err != nil {
		return 0, fmt.Errorf("delete %s: %w", what, err)
	}

	count, err := result.RowsAffected()
	if err != nil {
		return 0, fmt.Errorf("count deleted %s: %w", what, err)
	}

	return count, nil
}
