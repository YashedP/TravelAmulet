package pipeline

import (
	"context"
	"errors"
	"fmt"
	"maps"
	"net/url"
	"slices"
	"strconv"
	"strings"
	"time"

	"github.com/jmoiron/sqlx"
	"github.com/twmb/franz-go/pkg/kgo"
	"google.golang.org/protobuf/types/known/timestamppb"

	"github.com/YashedP/TravelAmulet/internal/events"
	"github.com/YashedP/TravelAmulet/internal/events/eventsv1"
)

const (
	// listedFor is how long Wikimedia's wikis list recent changes.
	listedFor = 30 * 24 * time.Hour
	// catchUpBatch is how many pages wait for Wikivoyage at once. An edit that
	// arrives meanwhile waits behind them, a second for each.
	catchUpBatch = 20
	listPageSize = "500"
)

// ErrTooLongAgo reports a gap that Wikivoyage's list no longer covers.
var ErrTooLongAgo = errors.New("wikivoyage lists changes for 30 days only: load a newer dump first")

// CatchUpPage is a page that changed, and its newest revision in the list.
type CatchUpPage struct {
	ID       int64
	Title    string
	Revision int64
	// Known is false for a page we do not hold: a new article, or no article at all.
	Known bool
}

// CatchUpPlan is what happened on Wikivoyage in a period and is missing here.
type CatchUpPlan struct {
	// Edits counts the edits found, and Current the changed pages that we already hold.
	Edits   int
	Current int
	Pages   []CatchUpPage
	// Moves, deletions, and restores name titles. Wikivoyage says what is true now.
	Events []*eventsv1.PageChange
}

// PlanCatchUp asks Wikivoyage what changed and compares it with the database. It
// changes nothing.
func PlanCatchUp(ctx context.Context, wiki *Wikivoyage, database *sqlx.DB, from, to time.Time) (CatchUpPlan, error) {
	var plan CatchUpPlan

	if time.Since(from) > listedFor {
		return plan, ErrTooLongAgo
	}

	changed := map[int64]CatchUpPage{}

	err := wiki.list(ctx, url.Values{
		"list": {"recentchanges"}, "rcstart": {isoTime(from)}, "rcend": {isoTime(to)}, "rcdir": {"newer"},
		"rcnamespace": {"0"}, "rctype": {"edit|new"}, "rcprop": {"title|ids|timestamp"}, "rclimit": {listPageSize},
	}, func(reply *wikiReply) {
		for _, edit := range reply.Query.RecentChanges {
			plan.Edits++

			if edit.PageID != 0 && edit.RevisionID > changed[edit.PageID].Revision {
				changed[edit.PageID] = CatchUpPage{ID: edit.PageID, Title: edit.Title, Revision: edit.RevisionID}
			}
		}
	})
	if err != nil {
		return plan, fmt.Errorf("list edits: %w", err)
	}

	if err := plan.compare(ctx, database, changed); err != nil {
		return plan, err
	}

	seen := map[string]bool{}

	for _, kind := range []string{"move", "delete"} {
		err := wiki.list(ctx, url.Values{
			"list": {"logevents"}, "letype": {kind}, "lestart": {isoTime(from)}, "leend": {isoTime(to)}, "ledir": {"newer"},
			"leprop": {"ids|title|type|timestamp|details"}, "lelimit": {listPageSize},
		}, func(reply *wikiReply) {
			for _, entry := range reply.Query.LogEvents {
				change := selectChange(entry.edit())
				if change == nil {
					continue
				}

				name := strings.Join([]string{change.GetKind().String(), change.GetTitle(), change.GetNewTitle()}, "|")
				if !seen[name] {
					seen[name] = true
					// Without a key it is not listed as a change that visitors see, and its age is no delay of ours.
					plan.Events = append(plan.Events, &eventsv1.PageChange{
						Kind: change.GetKind(), Title: change.GetTitle(), NewTitle: change.GetNewTitle(),
					})
				}
			}
		})
		if err != nil {
			return plan, fmt.Errorf("list log %s: %w", kind, err)
		}
	}

	return plan, nil
}

// compare leaves out the pages that we hold at the listed revision or a newer one.
func (p *CatchUpPlan) compare(ctx context.Context, database *sqlx.DB, changed map[int64]CatchUpPage) error {
	ids := slices.Sorted(maps.Keys(changed))

	var rows []struct {
		PageID     int64 `db:"page_id"`
		RevisionID int64 `db:"revision_id"`
	}

	err := database.SelectContext(ctx, &rows, `
		SELECT page_id, revision_id FROM article_sources WHERE page_id = ANY($1) AND NOT deleted
		UNION ALL
		SELECT p.page_id, v.revision_id FROM places p JOIN article_versions v ON v.place_id = p.id
		WHERE p.page_id = ANY($1) AND NOT EXISTS (SELECT 1 FROM article_sources s WHERE s.page_id = p.page_id)
	`, ids)
	if err != nil {
		return fmt.Errorf("read stored revisions: %w", err)
	}

	held := make(map[int64]int64, len(rows))
	for _, row := range rows {
		held[row.PageID] = row.RevisionID
	}

	for _, id := range ids {
		page := changed[id]

		revision, known := held[id]
		if known && revision >= page.Revision {
			p.Current++

			continue
		}

		page.Known = known
		p.Pages = append(p.Pages, page)
	}

	return nil
}

// CatchUp sends the plan through wikivoyage.page-changes, as if each page had
// just changed, a few at a time. settle returns when few of them are waiting, so
// that live edits do not queue behind thousands of pages. progress may be nil.
func CatchUp(ctx context.Context, kafka kafkaClient, plan *CatchUpPlan, settle func(context.Context) error, progress func(sent int)) error {
	// Moves and deletions first: they free titles that new pages may have taken.
	changes := slices.Clone(plan.Events)
	for _, page := range plan.Pages {
		changes = append(changes, &eventsv1.PageChange{Kind: eventsv1.PageChange_KIND_REFRESH, PageId: page.ID, Title: page.Title})
	}

	sent := 0

	for batch := range slices.Chunk(changes, catchUpBatch) {
		records := make([]*kgo.Record, 0, len(batch))

		for _, change := range batch {
			record, err := events.NewRecord(ctx, events.TopicPageChanges, change.GetTitle(), change)
			if err != nil {
				return err //nolint:wrapcheck // Says what failed.
			}

			records = append(records, record)
		}

		if err := kafka.ProduceSync(ctx, records...).FirstErr(); err != nil {
			return fmt.Errorf("send pages: %w", err)
		}

		if sent += len(batch); progress != nil {
			progress(sent)
		}

		if err := settle(ctx); err != nil {
			return err
		}
	}

	return nil
}

type listedEdit struct {
	PageID     int64  `json:"pageid"`
	Title      string `json:"title"`
	RevisionID int64  `json:"revid"`
}

type listedLog struct {
	ID        int64     `json:"logid"`
	Namespace int32     `json:"ns"`
	Title     string    `json:"title"`
	Type      string    `json:"type"`
	Action    string    `json:"action"`
	Timestamp time.Time `json:"timestamp"`
	Params    struct {
		Target string `json:"target_title"`
	} `json:"params"`
}

// edit gives a log entry the form in which the feed delivers it, so that one rule
// says which ones concern an article.
func (l *listedLog) edit() *eventsv1.WikiEdit {
	return &eventsv1.WikiEdit{
		Wiki: Wiki, Type: "log", Namespace: l.Namespace, Title: l.Title, LogId: l.ID, LogType: l.Type,
		LogAction: l.Action, LogTarget: l.Params.Target, EditedAt: timestamppb.New(l.Timestamp),
	}
}

// list reads every part of a list, and gives each to found.
func (w *Wikivoyage) list(ctx context.Context, parameters url.Values, found func(*wikiReply)) error {
	parameters.Set("action", "query")
	parameters.Set("format", "json")
	parameters.Set("formatversion", "2")
	parameters.Set("maxlag", strconv.Itoa(maxLag))

	for {
		var reply *wikiReply

		err := attempt(ctx, func(int) (err error) {
			reply, err = w.get(ctx, parameters)
			if err != nil && !errors.Is(err, errTryLater) {
				err = fmt.Errorf("%w: %w", errMessage, err)
			}

			return err
		})
		if err != nil {
			return err
		}

		found(reply)

		if len(reply.Continue) == 0 {
			return nil
		}

		for name, value := range reply.Continue {
			parameters.Set(name, value)
		}
	}
}

func isoTime(at time.Time) string {
	return at.UTC().Format(time.RFC3339)
}
