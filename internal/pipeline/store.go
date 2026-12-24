package pipeline

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"strconv"

	"github.com/jmoiron/sqlx"
	"google.golang.org/protobuf/proto"
	"google.golang.org/protobuf/types/known/timestamppb"

	"github.com/YashedP/TravelAmulet/internal/events"
	"github.com/YashedP/TravelAmulet/internal/events/eventsv1"
)

// ArticleStore keeps the newest state of each changed article.
type ArticleStore struct {
	db *sqlx.DB
}

func NewArticleStore(db *sqlx.DB) *ArticleStore {
	return &ArticleStore{db: db}
}

// HasChange reports whether a change was stored before.
func (s *ArticleStore) HasChange(ctx context.Context, key string) (bool, error) {
	var known bool
	if err := s.db.GetContext(ctx, &known, `SELECT EXISTS (SELECT 1 FROM article_changes WHERE change_key = $1)`, key); err != nil {
		return false, fmt.Errorf("look for change: %w", err)
	}

	return known, nil
}

// RevisionOf returns the page and revision we hold under a title, or zeros.
func (s *ArticleStore) RevisionOf(ctx context.Context, title string) (pageID, revisionID int64, err error) {
	err = s.db.QueryRowContext(ctx, `
		SELECT page_id, revision_id FROM article_sources WHERE title = $1 AND NOT deleted
		ORDER BY revision_id DESC LIMIT 1
	`, title).Scan(&pageID, &revisionID)
	if err != nil && !errors.Is(err, sql.ErrNoRows) {
		return 0, 0, fmt.Errorf("find stored revision: %w", err)
	}

	return pageID, revisionID, nil
}

// PagesTitled returns the pages we know under a title. A place counts only while
// it has no newer state in article_sources, because the worker can be behind.
func (s *ArticleStore) PagesTitled(ctx context.Context, title string) ([]int64, error) {
	var ids []int64

	err := s.db.SelectContext(ctx, &ids, `
		SELECT page_id FROM article_sources WHERE title = $1
		UNION
		SELECT p.page_id FROM places p
		WHERE p.title = $1 AND NOT EXISTS (SELECT 1 FROM article_sources s WHERE s.page_id = p.page_id)
	`, title)
	if err != nil {
		return nil, fmt.Errorf("find pages by title: %w", err)
	}

	return ids, nil
}

// Store writes three things in one transaction, or none of them: the change,
// the articles' new states, and the requests to embed them, which wait in the
// outbox. It reports false when the change was stored before.
//
// An article without a Model is one whose newest text is already here.
func (s *ArticleStore) Store(ctx context.Context, change *eventsv1.PageChange, articles []*Article) (bool, error) {
	transaction, err := s.db.BeginTxx(ctx, nil)
	if err != nil {
		return false, fmt.Errorf("begin: %w", err)
	}

	defer func() { _ = transaction.Rollback() }()

	fresh, err := insertChange(ctx, transaction, change, articles[0])
	if err != nil || !fresh {
		return false, err
	}

	for _, article := range articles {
		if article.Deleted || article.Model != "" {
			if err := upsertSource(ctx, transaction, article); err != nil {
				return false, err
			}
		}

		request := &eventsv1.EmbeddingRequest{
			Reason:      eventsv1.EmbeddingRequest_REASON_PAGE_CHANGED,
			PageId:      article.PageID,
			RevisionId:  article.RevisionID,
			RequestedAt: timestamppb.Now(),
		}
		if err := addToOutbox(ctx, transaction, events.TopicEmbeddingRequests, strconv.FormatInt(article.PageID, 10), request); err != nil {
			return false, err
		}
	}

	if err := transaction.Commit(); err != nil {
		return false, fmt.Errorf("commit: %w", err)
	}

	return true, nil
}

func insertChange(ctx context.Context, transaction *sqlx.Tx, change *eventsv1.PageChange, article *Article) (bool, error) {
	if change.GetChangeKey() == "" {
		return true, nil
	}

	// A move or a restore does not say which revision it left.
	revision := change.GetRevisionId()
	if revision == 0 {
		revision = article.RevisionID
	}

	result, err := transaction.ExecContext(ctx, `
		INSERT INTO article_changes
			(change_key, page_id, revision_id, title, bytes_changed, section, note, edited_at, read_at, bot, stored_at)
		VALUES ($1, $2, $3, $4, $5, NULLIF($6, ''), NULLIF($7, ''), $8, $9, $10, clock_timestamp())
		ON CONFLICT (change_key) DO NOTHING
	`, change.GetChangeKey(), article.PageID, revision, change.GetTitle(),
		change.BytesChanged, change.GetSection(), change.GetNote(), change.GetEditedAt().AsTime(), change.GetReadAt().AsTime(), change.Bot)
	if err != nil {
		return false, fmt.Errorf("store change: %w", err)
	}

	count, err := result.RowsAffected()
	if err != nil {
		return false, fmt.Errorf("store change: %w", err)
	}

	return count == 1, nil
}

// upsertSource keeps the newer text. A page that was deleted takes any text,
// because a restored one can come back at an older revision.
func upsertSource(ctx context.Context, transaction *sqlx.Tx, article *Article) error {
	var err error

	if article.Deleted {
		_, err = transaction.ExecContext(ctx, `
			INSERT INTO article_sources
				(page_id, title, namespace, model, revision_id, revised_at, wikitext, deleted, fetched_at)
			SELECT $1, COALESCE((SELECT title FROM places WHERE page_id = $1), ''), 0, '', 0,
			       clock_timestamp(), '', TRUE, clock_timestamp()
			ON CONFLICT (page_id) DO UPDATE SET wikitext = '', deleted = TRUE, fetched_at = excluded.fetched_at
		`, article.PageID)
	} else {
		_, err = transaction.NamedExecContext(ctx, `
			INSERT INTO article_sources AS s
				(page_id, title, namespace, model, revision_id, revised_at, wikitext, deleted, fetched_at)
			VALUES (:page_id, :title, :namespace, :model, :revision_id, :revised_at, :wikitext, FALSE, clock_timestamp())
			ON CONFLICT (page_id) DO UPDATE SET
				title = excluded.title, namespace = excluded.namespace, model = excluded.model,
				revision_id = excluded.revision_id, revised_at = excluded.revised_at,
				wikitext = excluded.wikitext, deleted = FALSE, fetched_at = excluded.fetched_at
			WHERE s.revision_id <= excluded.revision_id OR s.deleted
		`, article)
	}

	if err != nil {
		return fmt.Errorf("store article: %w", err)
	}

	return nil
}

// addToOutbox stores a message that is sent only if the transaction commits.
func addToOutbox(ctx context.Context, transaction *sqlx.Tx, topic, key string, message proto.Message) error {
	payload, err := proto.Marshal(message)
	if err != nil {
		return fmt.Errorf("encode message: %w", err)
	}

	headers, err := json.Marshal(events.Headers(ctx, message))
	if err != nil {
		return fmt.Errorf("encode headers: %w", err)
	}

	_, err = transaction.ExecContext(ctx, `
		INSERT INTO outbox (topic, key, payload, headers, created_at)
		VALUES ($1, $2, $3, $4::jsonb, clock_timestamp())
	`, topic, key, payload, string(headers))
	if err != nil {
		return fmt.Errorf("add to outbox: %w", err)
	}

	return nil
}
