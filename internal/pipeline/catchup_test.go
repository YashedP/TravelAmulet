package pipeline //nolint:testpackage // Uses the other tests' helpers.

import (
	"context"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"slices"
	"testing"
	"time"

	"google.golang.org/protobuf/proto"

	"github.com/YashedP/TravelAmulet/internal/events/eventsv1"
)

// Page 1 is behind, 2 is up to date, 3 is ahead, 4 is new, and 5 changed in the
// second part of the list. The log has a draft that became an article, a move
// twice, a move of a user page, a deletion, and a hidden revision.
func gapInWikivoyage(t *testing.T) *Wikivoyage {
	t.Helper()

	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		query := r.URL.Query()
		if query.Get("maxlag") == "" {
			http.Error(w, "no maxlag", http.StatusBadRequest)

			return
		}

		reply := ""

		switch query.Get("list") + query.Get("letype") + query.Get("rccontinue") {
		case "recentchanges":
			reply = `{"continue":{"rccontinue":"next","continue":"-||"},"query":{"recentchanges":[
				{"pageid":1,"title":"A","revid":11},{"pageid":1,"title":"A","revid":12},{"pageid":2,"title":"B","revid":20},
				{"pageid":3,"title":"C","revid":30},{"pageid":4,"title":"D","revid":40},{"pageid":0,"title":"Gone","revid":41}]}}`
		case "recentchangesnext":
			reply = `{"query":{"recentchanges":[{"pageid":1,"title":"A","revid":10},{"pageid":5,"title":"E","revid":50}]}}`
		case "logeventsmove":
			reply = `{"query":{"logevents":[
				{"logid":1,"ns":2,"title":"User:X/Draft","type":"move","action":"move","params":{"target_ns":0,"target_title":"F"}},
				{"logid":2,"ns":0,"title":"G","type":"move","action":"move","params":{"target_ns":0,"target_title":"H"}},
				{"logid":3,"ns":0,"title":"G","type":"move","action":"move_redir","params":{"target_ns":0,"target_title":"H"}},
				{"logid":4,"ns":2,"title":"User:X","type":"move","action":"move","params":{"target_ns":2,"target_title":"User:Y"}}]}}`
		case "logeventsdelete":
			reply = `{"query":{"logevents":[
				{"logid":5,"ns":0,"title":"I","type":"delete","action":"delete","params":{}},
				{"logid":6,"ns":0,"title":"J","type":"delete","action":"revision","params":{}}]}}`
		}

		_, _ = io.WriteString(w, reply)
	}))
	t.Cleanup(server.Close)

	wiki := NewWikivoyage(server.URL)
	wiki.every = 0

	return wiki
}

func TestCatchUpAsksForWhatIsMissing(t *testing.T) {
	t.Parallel()

	database := testDatabase(t)
	mustExec(t, database, `
		INSERT INTO places (id, page_id, title, url, kind, breadcrumb)
			SELECT 'wv-' || n, n AS page, 'T' || n, 'u', 'city', 'T' FROM unnest(ARRAY[1, 2, 5]) n;
		INSERT INTO article_versions (place_id, revision_id, revised_at, ingested_at, content_hash)
			SELECT id, CASE page_id WHEN 2 THEN 20 ELSE 1 END, '2026-12-01T00:00Z', '2026-12-02T00:00Z', '' FROM places;
		INSERT INTO article_sources (page_id, title, namespace, model, revision_id, revised_at, wikitext, deleted, fetched_at)
			VALUES (3, 'C', 0, 'wikitext', 31, now(), '', FALSE, now())`)

	from := time.Now().Add(-24 * time.Hour)

	plan, err := PlanCatchUp(t.Context(), gapInWikivoyage(t), database, from, time.Now())
	if err != nil {
		t.Fatalf("PlanCatchUp() error = %v", err)
	}

	want := []CatchUpPage{{1, "A", 12, true}, {4, "D", 40, false}, {5, "E", 50, true}}
	if plan.Edits != 8 || plan.Current != 2 || !slices.Equal(plan.Pages, want) {
		t.Errorf("plan = %+v", plan)
	}

	kafka := &memoryKafka{}
	settled := 0
	settle := func(context.Context) error {
		settled++

		return nil
	}

	if err := CatchUp(t.Context(), kafka, &plan, settle, nil); err != nil || settled != 1 {
		t.Fatalf("CatchUp() error = %v, settled %d times", err, settled)
	}

	sent := make([]string, 0, len(kafka.produced))

	for _, record := range kafka.produced {
		var change eventsv1.PageChange
		if err := proto.Unmarshal(record.Value, &change); err != nil || change.GetChangeKey() != "" {
			t.Fatalf("message = %v, %v", &change, err)
		}

		sent = append(sent, fmt.Sprintf("%s %s>%s %d", change.GetKind(), change.GetTitle(), change.GetNewTitle(), change.GetPageId()))
	}

	if wantSent := []string{
		"KIND_MOVE User:X/Draft>F 0", "KIND_MOVE G>H 0", "KIND_DELETE_OR_RESTORE I> 0",
		"KIND_REFRESH A> 1", "KIND_REFRESH D> 4", "KIND_REFRESH E> 5",
	}; !slices.Equal(sent, wantSent) {
		t.Errorf("sent = %q", sent)
	}

	if _, err := PlanCatchUp(t.Context(), gapInWikivoyage(t), database, from.Add(-listedFor), time.Now()); !errors.Is(err, ErrTooLongAgo) {
		t.Errorf("a gap of 31 days: error = %v", err)
	}
}
