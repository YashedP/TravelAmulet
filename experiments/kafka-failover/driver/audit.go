//go:build failover

package main

import (
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"time"

	"github.com/jmoiron/sqlx"
	"github.com/twmb/franz-go/pkg/kgo"
	"google.golang.org/protobuf/proto"

	"github.com/YashedP/TravelAmulet/internal/events"
	"github.com/YashedP/TravelAmulet/internal/events/eventsv1"
)

// late is a delay that a run without a failure never has.
const late = 5 * time.Second

// tally follows the messages of one topic.
type tally struct {
	Expected   int `json:"expected"`
	Lost       int `json:"lost"`
	Duplicated int `json:"duplicated"`
	Disordered int `json:"disordered"`

	copies map[string]int
	newest map[string]int64
}

func newTally() *tally { return &tally{copies: map[string]int{}, newest: map[string]int64{}} }

// see counts a message. order grows with each message of a key. Only a first
// copy can be out of order: a second one says nothing new.
func (t *tally) see(id, key string, order int64) {
	t.copies[id]++
	if t.copies[id] > 1 {
		t.Duplicated++

		return
	}

	if order < t.newest[key] {
		t.Disordered++
	}

	t.newest[key] = max(t.newest[key], order)
}

func (t *tally) expect(ids []string) {
	t.Expected = len(ids)
	for _, id := range ids {
		if t.copies[id] == 0 {
			t.Lost++
		}
	}
}

type result struct {
	Emitted         int               `json:"emitted"`
	Acknowledged    int               `json:"acknowledged"`
	SendErrors      map[string]int    `json:"send_errors"`
	Topics          map[string]*tally `json:"topics"`
	EditsStored     int               `json:"edits_stored"`
	EditsLost       int               `json:"edits_lost"`
	NeverSearchable int               `json:"never_searchable"`
	OutboxUnsent    int               `json:"outbox_unsent"`
	DeadLetters     int               `json:"dead_letters"`
	Requests        int               `json:"requests"`
	Content         string            `json:"content"`
	SettledMS       int64             `json:"settled_ms"`
	// Seconds from when an edit was due until it was searchable.
	DelayMedian float64 `json:"delay_median"`
	DelayP95    float64 `json:"delay_p95"`
	DelayMax    float64 `json:"delay_max"`
	// When the last edit that was late became searchable. 0 when none was.
	LastLateMS int64 `json:"last_late_ms"`
}

type storedEdit struct {
	ID           int64      `db:"revision_id"`
	SearchableAt *time.Time `db:"searchable_at"`
}

type sentRow struct {
	ID      int64  `db:"id"`
	Key     string `db:"key"`
	Payload []byte `db:"payload"`
	Unsent  bool   `db:"unsent"`
}

// audit waits until nothing moves any more, and then compares the feed, each
// topic, and the database, message by message.
func audit(ctx context.Context, args []string) error {
	flags := flag.NewFlagSet("audit", flag.ExitOnError)
	folder := flags.String("out", "", "the folder of `feed`")
	patience := flags.Duration("wait", 3*time.Minute, "")
	_ = flags.Parse(args)

	var emitted []emission

	due := map[int64]int64{}

	if err := readLines(filepath.Join(*folder, "emitted.jsonl"), func(line emission) {
		emitted = append(emitted, line)
		due[line.ID] = line.DueMS
	}); err != nil {
		return err
	}

	if len(emitted) == 0 {
		return errors.New("the feed sent nothing")
	}

	report := result{Emitted: len(emitted), SendErrors: map[string]int{}, Topics: map[string]*tally{}}

	if err := readLines(filepath.Join(*folder, "acked.jsonl"), func(line acknowledgement) {
		if line.Error == "" {
			report.Acknowledged++
		} else {
			report.SendErrors[line.Error]++
		}
	}); err != nil {
		return err
	}

	database, err := openDatabase(ctx)
	if err != nil {
		return err
	}
	defer database.Close()

	first, last := emitted[0].ID, emitted[len(emitted)-1].ID
	since := emitted[0].DueMS

	edits, err := settle(ctx, database, emitted, *patience)
	if err != nil {
		return err
	}

	report.SettledMS = time.Now().UnixMilli()
	report.EditsStored = len(edits)

	var all, changes []string

	stored := map[int64]bool{}
	delays := []float64{}

	for _, edit := range edits {
		stored[edit.ID] = true

		if edit.SearchableAt == nil {
			report.NeverSearchable++

			continue
		}

		at := edit.SearchableAt.UnixMilli()
		delay := at - due[edit.ID]
		delays = append(delays, float64(delay)/1000)

		if delay > late.Milliseconds() {
			report.LastLateMS = max(report.LastLateMS, at)
		}
	}

	slices.Sort(delays)

	if len(delays) > 0 {
		report.DelayMedian = delays[len(delays)/2]
		report.DelayP95 = delays[len(delays)*95/100]
		report.DelayMax = delays[len(delays)-1]
	}

	for _, event := range emitted {
		all = append(all, fmt.Sprint(event.ID))
		if event.Ours {
			changes = append(changes, fmt.Sprintf("rev:%d", event.ID))

			if !stored[event.ID] {
				report.EditsLost++
			}
		}
	}

	feedTally := newTally()
	if err := readTopic(ctx, events.TopicWikiEdits, since, func(record *kgo.Record) error {
		var edit eventsv1.WikiEdit
		if err := proto.Unmarshal(record.Value, &edit); err != nil {
			return err
		}

		if id := edit.GetRevisionId(); id >= first && id <= last {
			feedTally.see(edit.GetEventId(), string(record.Key), id)
		}

		return nil
	}); err != nil {
		return err
	}

	feedTally.expect(all)

	changeTally := newTally()
	if err := readTopic(ctx, events.TopicPageChanges, since, func(record *kgo.Record) error {
		var change eventsv1.PageChange
		if err := proto.Unmarshal(record.Value, &change); err != nil {
			return err
		}

		if id := change.GetRevisionId(); id >= first && id <= last {
			changeTally.see(change.GetChangeKey(), string(record.Key), id)
		}

		return nil
	}); err != nil {
		return err
	}

	changeTally.expect(changes)

	// A request's id is its content: it holds the nanosecond at which it was made.
	var rows []sentRow
	if err := database.SelectContext(ctx, &rows, `
		SELECT id, key, payload, sent_at IS NULL AS unsent FROM outbox WHERE created_at >= to_timestamp($1::float8 / 1000) ORDER BY id
	`, since); err != nil {
		return err
	}

	order := map[string]int64{}
	requests := []string{}

	for _, row := range rows {
		order[string(row.Payload)] = row.ID
		requests = append(requests, string(row.Payload))

		if row.Unsent {
			report.OutboxUnsent++
		}
	}

	report.Requests = len(order)

	requestTally := newTally()
	if err := readTopic(ctx, events.TopicEmbeddingRequests, since, func(record *kgo.Record) error {
		if id, known := order[string(record.Value)]; known {
			requestTally.see(string(record.Value), string(record.Key), id)
		}

		return nil
	}); err != nil {
		return err
	}

	requestTally.expect(requests)

	if err := readTopic(ctx, events.TopicDeadLetters, since, func(*kgo.Record) error {
		report.DeadLetters++

		return nil
	}); err != nil {
		return err
	}

	// Every edit left the articles as they were, so this must never change.
	if err := database.GetContext(ctx, &report.Content, `
		SELECT concat_ws(' ',
			(SELECT count(*) FROM places), (SELECT count(*) FROM passages), (SELECT count(*) FROM passage_vectors_1),
			(SELECT md5(string_agg(id::text, ',' ORDER BY id)) FROM passages),
			(SELECT md5(string_agg(passage_id || embedding::text, ',' ORDER BY passage_id)) FROM passage_vectors_1))
	`); err != nil {
		return err
	}

	report.Topics[events.TopicWikiEdits] = feedTally
	report.Topics[events.TopicPageChanges] = changeTally
	report.Topics[events.TopicEmbeddingRequests] = requestTally

	return json.NewEncoder(os.Stdout).Encode(report)
}

// settle waits until every edit is searchable, or until patience ends.
func settle(ctx context.Context, database *sqlx.DB, emitted []emission, patience time.Duration) ([]storedEdit, error) {
	ours := 0

	for _, event := range emitted {
		if event.Ours {
			ours++
		}
	}

	deadline := time.Now().Add(patience)

	for {
		var edits []storedEdit
		if err := database.SelectContext(ctx, &edits, `
			SELECT revision_id, searchable_at FROM article_changes WHERE revision_id BETWEEN $1 AND $2
		`, emitted[0].ID, emitted[len(emitted)-1].ID); err != nil {
			return nil, err
		}

		waiting := slices.ContainsFunc(edits, func(edit storedEdit) bool { return edit.SearchableAt == nil })
		if (len(edits) >= ours && !waiting) || time.Now().After(deadline) {
			// Copies can still be on their way.
			time.Sleep(3 * time.Second)

			return edits, nil
		}

		time.Sleep(time.Second)
	}
}
