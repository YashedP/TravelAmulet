package pipeline

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"slices"
	"strings"
	"time"

	"github.com/jackc/pgx/v5/pgconn"
	"github.com/twmb/franz-go/pkg/kgo"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/metric"
	"go.opentelemetry.io/otel/trace"

	"github.com/YashedP/TravelAmulet/internal/events"
	"github.com/YashedP/TravelAmulet/internal/events/eventsv1"
	"github.com/YashedP/TravelAmulet/internal/telemetry"
)

// missingRevisionTries is how often a revision is asked for: Wikivoyage's own
// copies can be a moment behind its feed.
const missingRevisionTries = 3

type articleSource interface {
	Revision(ctx context.Context, id int64) (*Article, error)
	ByTitle(ctx context.Context, title string) (*Article, error)
	ByID(ctx context.Context, id int64) (*Article, error)
}

type articleStore interface {
	HasChange(ctx context.Context, key string) (bool, error)
	RevisionOf(ctx context.Context, title string) (pageID, revisionID int64, err error)
	PagesTitled(ctx context.Context, title string) ([]int64, error)
	Store(ctx context.Context, change *eventsv1.PageChange, articles []*Article) (bool, error)
}

var (
	_ articleSource = (*Wikivoyage)(nil)
	_ articleStore  = (*ArticleStore)(nil)
)

// Fetcher asks Wikivoyage for each changed article and stores its new state
// together with a request to embed it.
type Fetcher struct {
	kafka        kafkaClient
	wiki         articleSource
	store        articleStore
	retryMissing time.Duration
	changes      metric.Int64Counter
}

func NewFetcher(kafka kafkaClient, wiki articleSource, store articleStore) *Fetcher {
	return &Fetcher{
		kafka: kafka, wiki: wiki, store: store, retryMissing: firstRetry,
		changes: telemetry.Counter("travelamulet.pipeline.page_changes", "Changed Wikivoyage pages handled"),
	}
}

func (f *Fetcher) Run(ctx context.Context) error {
	return consume(ctx, f.kafka, "fetch", f.handle)
}

func (f *Fetcher) handle(ctx context.Context, record *kgo.Record) (err error) {
	var change eventsv1.PageChange
	if err := decode(record, &change); err != nil {
		return err
	}

	ctx, span := telemetry.Tracer().Start(events.TraceContext(ctx, record), "fetch article", trace.WithSpanKind(trace.SpanKindConsumer),
		trace.WithAttributes(attribute.String("change.key", change.GetChangeKey()), attribute.String("change.kind", change.GetKind().String())))
	defer func() {
		markSpan(span, err)
		span.End()
	}()

	outcome, err := f.apply(ctx, &change)
	if isOwnFault(err) {
		err = fmt.Errorf("%w: %w", errMessage, err)
	}

	if err != nil {
		return err
	}

	span.SetAttributes(attribute.String("change.outcome", outcome))
	f.changes.Add(ctx, 1, metric.WithAttributes(attribute.String("outcome", outcome)))
	slog.InfoContext(ctx, "page change handled", "outcome", outcome, "kind", change.GetKind().String(), "title", change.GetTitle(), "revision_id", change.GetRevisionId())

	return nil
}

// isOwnFault is true for an error that this page would cause again: a reply we
// cannot use, or a value the database refuses (PostgreSQL's classes 22, 23, and 54).
func isOwnFault(err error) bool {
	if refused, ok := errors.AsType[*pgconn.PgError](err); ok {
		return slices.ContainsFunc([]string{"22", "23", "54"}, func(class string) bool { return strings.HasPrefix(refused.Code, class) })
	}

	return errors.Is(err, errBadReply) && !errors.Is(err, errTryLater)
}

func (f *Fetcher) apply(ctx context.Context, change *eventsv1.PageChange) (string, error) {
	if key := change.GetChangeKey(); key != "" {
		known, err := f.store.HasChange(ctx, key)
		if err != nil || known {
			return "repeated", err //nolint:wrapcheck // Says what failed.
		}
	}

	articles, err := f.fetch(ctx, change)
	if errors.Is(err, errNoRevision) {
		// Deleted or hidden since. If the page is gone, that is a change of its own.
		return "gone", nil
	}

	if err != nil {
		return "", err
	}

	if len(articles) == 0 {
		return "unknown_page", nil
	}

	stored, err := f.store.Store(ctx, change, articles)
	if err != nil {
		return "", err //nolint:wrapcheck // Says what failed.
	}

	if !stored {
		return "repeated", nil
	}

	return "stored", nil
}

// fetch returns the pages that a change touched, as they are now. An edit's page
// comes at the edit's own revision.
func (f *Fetcher) fetch(ctx context.Context, change *eventsv1.PageChange) ([]*Article, error) {
	switch change.GetKind() {
	case eventsv1.PageChange_KIND_EDIT:
		return f.fetchEdit(ctx, change)
	case eventsv1.PageChange_KIND_MOVE:
		article, err := f.wiki.ByTitle(ctx, change.GetNewTitle())
		if err != nil {
			return nil, err //nolint:wrapcheck // Says what failed.
		}

		if article != nil {
			return []*Article{article}, nil
		}

		// Moved on or deleted since: what we hold under the old title decides.
		return f.currentStates(ctx, change.GetTitle())
	case eventsv1.PageChange_KIND_DELETE_OR_RESTORE:
		articles, err := f.currentStates(ctx, change.GetTitle())
		if err != nil {
			return nil, err
		}

		article, err := f.wiki.ByTitle(ctx, change.GetTitle())
		if err != nil {
			return nil, err //nolint:wrapcheck // Says what failed.
		}

		if article != nil && !containsPage(articles, article.PageID) {
			articles = append(articles, article)
		}

		return articles, nil
	case eventsv1.PageChange_KIND_REFRESH:
		article, err := f.currentState(ctx, change.GetPageId())
		if err != nil {
			return nil, err
		}

		return []*Article{article}, nil
	case eventsv1.PageChange_KIND_UNSPECIFIED:
	}

	return nil, fmt.Errorf("%w: unknown kind %s", errMessage, change.GetKind())
}

func (f *Fetcher) fetchEdit(ctx context.Context, change *eventsv1.PageChange) ([]*Article, error) {
	pageID, revision, err := f.store.RevisionOf(ctx, change.GetTitle())
	if err != nil {
		return nil, err //nolint:wrapcheck // Says what failed.
	}

	if revision >= change.GetRevisionId() {
		// We already have this text or a newer one. Only the change is new.
		return []*Article{{PageID: pageID, Title: change.GetTitle(), RevisionID: revision}}, nil
	}

	for try := 1; ; try++ {
		article, err := f.wiki.Revision(ctx, change.GetRevisionId())
		if err == nil {
			return []*Article{article}, nil
		}

		if !errors.Is(err, errNoRevision) || try == missingRevisionTries || !sleep(ctx, f.retryMissing) {
			return nil, err //nolint:wrapcheck // Says what failed.
		}
	}
}

// currentStates asks for every page we hold under a title, by its id: a title
// can belong to another page by now.
func (f *Fetcher) currentStates(ctx context.Context, title string) ([]*Article, error) {
	ids, err := f.store.PagesTitled(ctx, title)
	if err != nil {
		return nil, err //nolint:wrapcheck // Says what failed.
	}

	articles := make([]*Article, 0, len(ids))

	for _, id := range ids {
		article, err := f.currentState(ctx, id)
		if err != nil {
			return nil, err
		}

		articles = append(articles, article)
	}

	return articles, nil
}

func (f *Fetcher) currentState(ctx context.Context, id int64) (*Article, error) {
	article, err := f.wiki.ByID(ctx, id)
	if err != nil {
		return nil, err //nolint:wrapcheck // Says what failed.
	}

	if article == nil {
		article = &Article{PageID: id, Deleted: true}
	}

	return article, nil
}

func containsPage(articles []*Article, id int64) bool {
	for _, article := range articles {
		if article.PageID == id {
			return true
		}
	}

	return false
}
