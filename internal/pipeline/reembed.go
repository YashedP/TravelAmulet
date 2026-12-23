package pipeline

import (
	"context"
	"fmt"
	"strconv"

	"github.com/jmoiron/sqlx"
	"github.com/twmb/franz-go/pkg/kgo"
	"google.golang.org/protobuf/types/known/timestamppb"

	"github.com/YashedP/TravelAmulet/internal/events"
	"github.com/YashedP/TravelAmulet/internal/events/eventsv1"
)

const reembedBatch = 1000

// ReembedOptions choose the pages.
type ReembedOptions struct {
	// Pages is how many, or 0 for all.
	Pages int
	// Shortest takes the pages with the least text first instead of the oldest.
	Shortest bool
	// Recompute runs the model over every passage. Without it only vectors that
	// an index version lacks are made.
	Recompute bool
}

// ReembedPlan is the work that Reembed would hand out.
type ReembedPlan struct {
	PageIDs  []int64
	Passages int64
}

// PlanReembed finds the pages, and changes nothing.
func PlanReembed(ctx context.Context, database *sqlx.DB, options ReembedOptions) (ReembedPlan, error) {
	order := "page_id"
	if options.Shortest {
		order = "tokens, page_id"
	}

	var rows []struct {
		PageID   int64 `db:"page_id"`
		Passages int64 `db:"passages"`
		Tokens   int64 `db:"tokens"`
	}

	err := database.SelectContext(ctx, &rows, `
		SELECT p.page_id, count(*) AS passages, sum(s.token_count) AS tokens
		FROM places p JOIN passages s ON s.place_id = p.id
		GROUP BY p.page_id ORDER BY `+order+` LIMIT NULLIF($1, 0)
	`, options.Pages)
	if err != nil {
		return ReembedPlan{}, fmt.Errorf("find pages: %w", err)
	}

	plan := ReembedPlan{PageIDs: make([]int64, 0, len(rows))}
	for _, row := range rows {
		plan.PageIDs = append(plan.PageIDs, row.PageID)
		plan.Passages += row.Passages
	}

	return plan, nil
}

// Reembed asks the workers for every page of the plan. It needs no outbox:
// nothing else has to change with it, and running it again is harmless.
func Reembed(ctx context.Context, kafka kafkaClient, plan ReembedPlan, recompute bool) error {
	reason := eventsv1.EmbeddingRequest_REASON_BACKFILL
	if recompute {
		reason = eventsv1.EmbeddingRequest_REASON_RECOMPUTE
	}

	records := make([]*kgo.Record, 0, reembedBatch)

	for index, page := range plan.PageIDs {
		record, err := events.NewRecord(ctx, events.TopicEmbeddingRequests, strconv.FormatInt(page, 10),
			&eventsv1.EmbeddingRequest{Reason: reason, PageId: page, RequestedAt: timestamppb.Now()})
		if err != nil {
			return err //nolint:wrapcheck // Says what failed.
		}

		records = append(records, record)
		if len(records) < reembedBatch && index < len(plan.PageIDs)-1 {
			continue
		}

		if err := kafka.ProduceSync(ctx, records...).FirstErr(); err != nil {
			return fmt.Errorf("request pages: %w", err)
		}

		records = records[:0]
	}

	return nil
}
