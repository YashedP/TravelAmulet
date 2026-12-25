package pipeline //nolint:testpackage // Shortens the waits.

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"slices"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/jmoiron/sqlx"
	"github.com/twmb/franz-go/pkg/kadm"
	"github.com/twmb/franz-go/pkg/kgo"
	"google.golang.org/protobuf/proto"
	"google.golang.org/protobuf/types/known/timestamppb"

	"github.com/YashedP/TravelAmulet/internal/db"
	"github.com/YashedP/TravelAmulet/internal/events"
	"github.com/YashedP/TravelAmulet/internal/events/eventsv1"
)

var errKilled = errors.New("killed")

// migrating is held because goose keeps its settings in package variables.
//
//nolint:gochecknoglobals // It guards a global.
var migrating sync.Mutex

func testDatabase(t *testing.T) *sqlx.DB {
	t.Helper()

	dsn := os.Getenv("TRAVELAMULET_POSTGRES_TEST_DSN")
	if dsn == "" {
		t.Skip("TRAVELAMULET_POSTGRES_TEST_DSN is not set")
	}

	admin, err := sqlx.Open("pgx", dsn)
	if err != nil {
		t.Fatalf("open database: %v", err)
	}

	schema := "pipeline_test_" + strings.ReplaceAll(uuid.NewString(), "-", "")
	mustExec(t, admin, "CREATE SCHEMA "+schema)
	t.Cleanup(func() {
		_, _ = admin.ExecContext(context.Background(), "DROP SCHEMA "+schema+" CASCADE")
		_ = admin.Close()
	})

	// In the address, because a cancelled query closes its connection.
	database, err := sqlx.Open("pgx", dsn+"&search_path="+schema)
	if err != nil {
		t.Fatalf("open schema: %v", err)
	}

	t.Cleanup(func() { _ = database.Close() })

	migrating.Lock()
	defer migrating.Unlock()

	if err := db.RunMigrations(database.DB, "pgx"); err != nil {
		t.Fatalf("RunMigrations() error = %v", err)
	}

	return database
}

func mustExec(t *testing.T, database *sqlx.DB, query string) {
	t.Helper()

	if _, err := database.ExecContext(context.Background(), query); err != nil {
		t.Fatalf("exec %q: %v", query, err)
	}
}

// memoryKafka is a kafkaClient whose messages come from a list. handled counts
// commits, and afterProduce runs once a message is "in Kafka".
type memoryKafka struct {
	waiting      []*kgo.Record
	produced     []*kgo.Record
	handled      int
	stop         context.CancelFunc
	afterProduce func() error
}

func (m *memoryKafka) PollRecords(context.Context, int) kgo.Fetches {
	if len(m.waiting) == 0 {
		m.stop()

		return nil
	}

	records := m.waiting
	m.waiting = nil

	return kgo.Fetches{{Topics: []kgo.FetchTopic{{Partitions: []kgo.FetchPartition{{Records: records}}}}}}
}

func (m *memoryKafka) ProduceSync(_ context.Context, records ...*kgo.Record) kgo.ProduceResults {
	m.produced = append(m.produced, records...)

	if m.afterProduce != nil {
		if err := m.afterProduce(); err != nil {
			return kgo.ProduceResults{{Err: err}}
		}
	}

	return kgo.ProduceResults{{}}
}

func (m *memoryKafka) CommitRecords(_ context.Context, records ...*kgo.Record) error {
	m.handled += len(records)

	return nil
}

func record(t *testing.T, topic string, message proto.Message) *kgo.Record {
	t.Helper()

	made, err := events.NewRecord(t.Context(), topic, "key", message)
	if err != nil {
		t.Fatalf("NewRecord() error = %v", err)
	}

	return made
}

// stubWiki is Wikivoyage's API with these pages.
type stubWiki struct {
	*Wikivoyage

	requests atomic.Int64
	pages    map[string]any // By "revids=1", "titles=Kyoto", or "pageids=7".
}

func newStubWiki(t *testing.T, pages map[string]any) *stubWiki {
	t.Helper()

	stub := &stubWiki{pages: pages}
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		stub.requests.Add(1)

		if !strings.Contains(r.UserAgent(), "https://github.com/YashedP/TravelAmulet") {
			http.Error(w, "no contact in User-Agent", http.StatusForbidden)

			return
		}

		found := []any{}

		for _, by := range []string{"revids", "titles", "pageids"} {
			if value := r.URL.Query().Get(by); value != "" && stub.pages[by+"="+value] != nil {
				found = append(found, stub.pages[by+"="+value])
			}
		}

		_ = json.NewEncoder(w).Encode(map[string]any{"query": map[string]any{"pages": found}})
	}))
	t.Cleanup(server.Close)

	stub.Wikivoyage = NewWikivoyage(server.URL)
	stub.every = 0

	return stub
}

func page(id, revision int, title, text string) map[string]any {
	return map[string]any{"pageid": id, "ns": 0, "title": title, "revisions": []any{map[string]any{
		"revid": revision, "timestamp": "2026-12-23T18:00:00Z",
		"slots": map[string]any{"main": map[string]any{"contentmodel": "wikitext", "content": text}},
	}}}
}

func edit(revision int64, title string) *eventsv1.PageChange {
	size := int64(12)

	return &eventsv1.PageChange{
		Kind: eventsv1.PageChange_KIND_EDIT, ChangeKey: "rev:" + formatInt(revision), Title: title, RevisionId: revision,
		BytesChanged: &size, Section: "See", EditedAt: timestamppb.Now(), ReadAt: timestamppb.Now(),
	}
}

type outcome struct {
	Sources  string `db:"sources"`
	Changes  int    `db:"changes"`
	Requests int    `db:"requests"`
}

func readOutcome(t *testing.T, database *sqlx.DB) outcome {
	t.Helper()

	var got outcome
	if err := database.GetContext(t.Context(), &got, `
		SELECT (SELECT COALESCE(string_agg(format('%s %s@%s %s%s', page_id, title, revision_id, wikitext,
		                                          CASE WHEN deleted THEN 'deleted' ELSE '' END), ', ' ORDER BY page_id), '')
		        FROM article_sources) AS sources,
		       (SELECT count(*) FROM article_changes) AS changes, (SELECT count(*) FROM outbox) AS requests
	`); err != nil {
		t.Fatalf("read outcome: %v", err)
	}

	return got
}

func testFetcher(database *sqlx.DB, wiki articleSource) *Fetcher {
	fetcher := NewFetcher(nil, wiki, NewArticleStore(database))
	fetcher.retryMissing = time.Millisecond

	return fetcher
}

func applyAll(t *testing.T, fetcher *Fetcher, changes ...*eventsv1.PageChange) []string {
	t.Helper()

	outcomes := make([]string, 0, len(changes))

	for _, change := range changes {
		got, err := fetcher.apply(t.Context(), change)
		if err != nil {
			t.Fatalf("apply(%v) error = %v", change, err)
		}

		outcomes = append(outcomes, got)
	}

	return outcomes
}

func TestFetcherStoresEachChangeOnceAndTheNewestText(t *testing.T) {
	t.Parallel()

	database := testDatabase(t)
	wiki := newStubWiki(t, map[string]any{"revids=10": page(7, 10, "Kyoto", "ten"), "revids=12": page(7, 12, "Kyoto", "twelve")})
	outcomes := applyAll(t, testFetcher(database, wiki),
		edit(12, "Kyoto"),
		edit(12, "Kyoto"), // Delivered twice.
		edit(10, "Kyoto"), // Delivered late.
		edit(99, "Osaka"), // Deleted before we asked.
	)

	if want := []string{"stored", "repeated", "stored", "gone"}; !slices.Equal(outcomes, want) {
		t.Errorf("outcomes = %v, want %v", outcomes, want)
	}

	if got, want := readOutcome(t, database), (outcome{"7 Kyoto@12 twelve", 2, 2}); got != want {
		t.Errorf("database = %+v, want %+v", got, want)
	}

	// Once for revision 12, three times for the one that is gone.
	if got := wiki.requests.Load(); got != 4 {
		t.Errorf("requests to Wikivoyage = %d, want 4", got)
	}
}

func TestStoreKeepsTheNewerTextWhenAnOlderOneArrives(t *testing.T) {
	t.Parallel()

	database := testDatabase(t)
	store := NewArticleStore(database)

	for _, revision := range []int64{12, 10} {
		article := &Article{PageID: 7, Title: "Kyoto", Model: "wikitext", RevisionID: revision, Wikitext: "text"}
		if _, err := store.Store(t.Context(), edit(revision, "Kyoto"), []*Article{article}); err != nil {
			t.Fatalf("Store() error = %v", err)
		}
	}

	if got, want := readOutcome(t, database), (outcome{"7 Kyoto@12 text", 2, 2}); got != want {
		t.Errorf("database = %+v, want %+v", got, want)
	}
}

func TestFetcherFollowsMovesDeletionsAndRestores(t *testing.T) {
	t.Parallel()

	database := testDatabase(t)
	mustExec(t, database, `INSERT INTO places (id, page_id, title, url, kind, breadcrumb) VALUES
		('wv-7', 7, 'Bombay', 'u', 'city', 'Bombay'), ('wv-8', 8, 'Spam', 'u', 'city', 'Spam')`)

	wiki := newStubWiki(t, map[string]any{
		"titles=Mumbai": page(7, 20, "Mumbai", "moved"), "pageids=7": page(7, 20, "Mumbai", "moved"),
		"titles=Bombay": page(9, 21, "Bombay", "#REDIRECT [[Mumbai]]"),
	})
	fetcher := testFetcher(database, wiki)
	logged := func(id string, kind eventsv1.PageChange_Kind, title, newTitle string) *eventsv1.PageChange {
		return &eventsv1.PageChange{Kind: kind, ChangeKey: "log:" + id, Title: title, NewTitle: newTitle}
	}

	outcomes := applyAll(t, fetcher,
		logged("1", eventsv1.PageChange_KIND_MOVE, "Bombay", "Mumbai"),
		logged("2", eventsv1.PageChange_KIND_DELETE_OR_RESTORE, "Spam", ""),
		logged("3", eventsv1.PageChange_KIND_DELETE_OR_RESTORE, "Never seen", ""),
		// The place wv-7 is still called Bombay until the worker has run. Deleting
		// the redirect of that name must not delete Mumbai.
		logged("4", eventsv1.PageChange_KIND_DELETE_OR_RESTORE, "Bombay", ""),
	)
	if want := []string{"stored", "stored", "unknown_page", "stored"}; !slices.Equal(outcomes, want) {
		t.Errorf("outcomes = %v, want %v", outcomes, want)
	}

	want := "7 Mumbai@20 moved, 8 Spam@0 deleted, 9 Bombay@21 #REDIRECT [[Mumbai]]"
	if got := readOutcome(t, database).Sources; got != want {
		t.Errorf("sources = %q, want %q", got, want)
	}

	// Restored, at a revision older than some it had.
	wiki.pages["pageids=8"] = page(8, 5, "Spam", "good")

	applyAll(t, fetcher, logged("5", eventsv1.PageChange_KIND_DELETE_OR_RESTORE, "Spam", ""))

	if got := readOutcome(t, database).Sources; !strings.Contains(got, "8 Spam@5 good,") {
		t.Errorf("sources after the restore = %q", got)
	}
}

func TestWikivoyageSaysWhenToTryLater(t *testing.T) {
	t.Parallel()

	for name, reply := range map[string]http.HandlerFunc{
		"busy": func(w http.ResponseWriter, _ *http.Request) {
			w.Header().Set("Retry-After", "7")
			_, _ = w.Write([]byte(`{"error":{"code":"maxlag","info":"Waiting for a database"}}`))
		},
		"limited": func(w http.ResponseWriter, _ *http.Request) {
			w.Header().Set("Retry-After", "7")
			w.WriteHeader(http.StatusTooManyRequests)
		},
	} {
		server := httptest.NewServer(reply)
		_, err := NewWikivoyage(server.URL).ByID(t.Context(), 1)

		server.Close()

		if later, ok := errors.AsType[*tryLaterError](err); !ok || later.after != 7*time.Second || isOwnFault(err) {
			t.Errorf("%s: error = %v, want to try again after 7s", name, err)
		}
	}
}

func TestConsumeSetsAsideOnlyWhatFailsByItself(t *testing.T) {
	t.Parallel()

	ctx, cancel := context.WithCancel(t.Context())
	defer cancel()

	kafka := &memoryKafka{stop: cancel, waiting: []*kgo.Record{
		{Topic: events.TopicPageChanges, Key: []byte("bad"), Value: []byte{0xff}},
		record(t, events.TopicPageChanges, edit(1, "Kyoto")),
	}}
	outages := 1

	err := consume(ctx, kafka, "test", func(_ context.Context, record *kgo.Record) error {
		if err := decode(record, &eventsv1.PageChange{}); err != nil {
			return err
		}

		if outages > 0 {
			outages--

			return errKilled
		}

		return nil
	})
	if err != nil {
		t.Fatalf("consume() error = %v", err)
	}

	if len(kafka.produced) != 1 || kafka.handled != 2 {
		t.Fatalf("set aside %d and committed %d messages, want 1 and 2", len(kafka.produced), kafka.handled)
	}

	var letter eventsv1.DeadLetter
	if err := proto.Unmarshal(kafka.produced[0].Value, &letter); err != nil {
		t.Fatalf("Unmarshal() error = %v", err)
	}

	if string(letter.GetKey()) != "bad" || letter.GetAttempts() != 3 || letter.GetError() == "" {
		t.Errorf("dead letter = %v", &letter)
	}
}

func TestRelayKilledBeforeItsCommitSendsAgain(t *testing.T) {
	t.Parallel()

	database := testDatabase(t)

	for page := range 3 {
		article := &Article{PageID: int64(page), Title: "T", Model: "wikitext", RevisionID: 1}
		if _, err := NewArticleStore(database).Store(t.Context(), edit(int64(page+1), "T"), []*Article{article}); err != nil {
			t.Fatalf("Store() error = %v", err)
		}
	}

	kafka := &memoryKafka{afterProduce: func() error { return errKilled }}
	relay := NewRelay(database, kafka)

	if _, err := relay.sendBatch(t.Context()); !errors.Is(err, errKilled) {
		t.Fatalf("sendBatch() error = %v, want %v", err, errKilled)
	}

	kafka.afterProduce = nil

	for range 2 {
		if _, err := relay.sendBatch(t.Context()); err != nil {
			t.Fatalf("sendBatch() error = %v", err)
		}
	}

	// All three twice, and nothing more once they are marked.
	if got := len(kafka.produced); got != 6 {
		t.Errorf("sent %d messages, want 6", got)
	}

	headers := events.HeaderMap(kafka.produced[0])
	if headers[events.SchemaHeader] != "travelamulet.events.v1.EmbeddingRequest" {
		t.Errorf("headers = %v", headers)
	}
}

// The whole Go half against a real broker: an edit in the raw topic ends as one
// request to embed, however often it is delivered.
func TestPipelineFromTheFeedToTheRequest(t *testing.T) {
	t.Parallel()

	brokers := os.Getenv("TRAVELAMULET_KAFKA_TEST_BROKERS")
	if brokers == "" {
		t.Skip("TRAVELAMULET_KAFKA_TEST_BROKERS is not set")
	}

	database := testDatabase(t)
	suffix := uuid.NewString()

	connect := func(options ...kgo.Opt) *kgo.Client {
		client, err := kgo.NewClient(append(options, kgo.SeedBrokers(brokers))...)
		if err != nil {
			t.Fatalf("NewClient() error = %v", err)
		}

		t.Cleanup(client.Close)

		return client
	}

	kafka := connect()
	if err := events.EnsureTopics(t.Context(), kadm.NewClient(kafka)); err != nil {
		t.Fatalf("EnsureTopics() error = %v", err)
	}

	// The topics can hold what other tests left, so this page is nobody else's.
	id := int(time.Now().UnixNano() / int64(time.Microsecond))
	raw := &eventsv1.WikiEdit{
		Wiki: Wiki, Type: "edit", Title: "Kyoto", RevisionId: int64(id), PreviousRevisionId: 11, EditedAt: timestamppb.Now(), ReadAt: timestamppb.Now(),
		Comment: "/* See */ new museum",
	}
	other := proto.CloneOf(raw)
	other.Wiki = "enwiki"

	if err := kafka.ProduceSync(t.Context(), record(t, events.TopicWikiEdits, raw), record(t, events.TopicWikiEdits, other), record(t, events.TopicWikiEdits, raw)).FirstErr(); err != nil {
		t.Fatalf("ProduceSync() error = %v", err)
	}

	ctx, cancel := context.WithCancel(t.Context())
	done := make(chan error, 3)
	wiki := newStubWiki(t, map[string]any{fmt.Sprintf("revids=%d", id): page(id, id, "Kyoto", "text")})
	filter := NewFilter(connect(ConsumerOptions("filter-"+suffix, events.TopicWikiEdits)...))
	fetcher := NewFetcher(connect(ConsumerOptions("fetch-"+suffix, events.TopicPageChanges)...), wiki, NewArticleStore(database))
	fetcher.retryMissing = time.Millisecond
	relay := NewRelay(database, kafka)

	for _, run := range []func(context.Context) error{filter.Run, fetcher.Run, relay.Run} {
		go func() { done <- run(ctx) }()
	}

	requests := connect(ConsumerOptions("requests-"+suffix, events.TopicEmbeddingRequests)...)
	wait, stopWaiting := context.WithTimeout(t.Context(), 30*time.Second)

	defer stopWaiting()

	received := 0

	for wait.Err() == nil {
		for _, record := range requests.PollRecords(wait, 100).Records() {
			if string(record.Key) != strconv.Itoa(id) {
				continue
			}

			if received++; received == 1 {
				// Time for the repeated edit to do harm.
				time.AfterFunc(time.Second, stopWaiting)
			}
		}
	}

	cancel()

	for range 3 {
		if err := <-done; err != nil {
			t.Errorf("a part stopped with %v", err)
		}
	}

	if received != 1 {
		t.Errorf("received %d requests, want 1", received)
	}

	if got, want := readOutcome(t, database), (outcome{fmt.Sprintf("%d Kyoto@%d text", id, id), 1, 1}); got != want {
		t.Errorf("database = %+v, want %+v", got, want)
	}

	var note string
	if err := database.GetContext(t.Context(), &note, `SELECT concat_ws('|', section, note, bytes_changed, bot) FROM article_changes`); err != nil || note != "See|new museum|f" {
		t.Errorf("change = %q, error = %v", note, err)
	}
}

func TestDelaysAreMeasuredOnce(t *testing.T) {
	t.Parallel()

	database := testDatabase(t)
	mustExec(t, database, `INSERT INTO article_changes (change_key, page_id, revision_id, title, edited_at, read_at, stored_at, searchable_at)
		VALUES ('a', 1, 1, 'T', '2026-12-23T18:00Z', '2026-12-23T18:01Z', '2026-12-23T18:02Z', '2026-12-23T18:03Z'),
		       ('b', 1, 2, 'T', '2026-12-23T18:00Z', '2026-12-23T18:01Z', '2026-12-23T18:02Z', NULL)`)

	for range 2 {
		if err := NewMonitor(database, nil).measureDelays(t.Context()); err != nil {
			t.Fatalf("measureDelays() error = %v", err)
		}
	}

	var measured string
	if err := database.GetContext(t.Context(), &measured, `SELECT string_agg(change_key, ',') FROM article_changes WHERE measured_at IS NOT NULL`); err != nil || measured != "a" {
		t.Errorf("measured = %q, error = %v, want only the searchable one", measured, err)
	}
}

func TestReembedAsksForEachPageOnce(t *testing.T) {
	t.Parallel()

	database := testDatabase(t)
	mustExec(t, database, `
		INSERT INTO places (id, page_id, title, url, kind, breadcrumb)
			SELECT 'wv-' || n, n AS page, 'T' || n, 'u', 'city', 'T' FROM generate_series(1, 3) n;
		INSERT INTO article_versions (place_id, revision_id, revised_at, ingested_at, content_hash)
			SELECT id, 1, '2026-12-23T18:00Z', '2026-12-23T18:00Z', '' FROM places;
		INSERT INTO passages (id, place_id, revision_id, ordinal, title, breadcrumb, section_path, text, token_count, content_hash)
			SELECT gen_random_uuid(), id, 1, o, title, 'T', '', 'text', 10 - page_id, '' FROM places, generate_series(1, 2) o`)

	plan, err := PlanReembed(t.Context(), database, ReembedOptions{Pages: 2, Shortest: true})
	if err != nil || !slices.Equal(plan.PageIDs, []int64{3, 2}) || plan.Passages != 4 {
		t.Fatalf("PlanReembed() = %+v, %v", plan, err)
	}

	kafka := &memoryKafka{}
	if err := Reembed(t.Context(), kafka, plan, true); err != nil {
		t.Fatalf("Reembed() error = %v", err)
	}

	var request eventsv1.EmbeddingRequest
	if len(kafka.produced) != 2 || proto.Unmarshal(kafka.produced[0].Value, &request) != nil ||
		request.GetPageId() != 3 || request.GetReason() != eventsv1.EmbeddingRequest_REASON_RECOMPUTE {
		t.Errorf("sent %d requests, the first is %v", len(kafka.produced), &request)
	}
}

func TestSelectChange(t *testing.T) {
	t.Parallel()

	size := func(n int64) *int64 { return &n }

	for name, tt := range map[string]struct {
		edit *eventsv1.WikiEdit
		want string
	}{
		"edit":              {&eventsv1.WikiEdit{Wiki: Wiki, Type: "edit", RevisionId: 5, Length: size(3), PreviousLength: size(10)}, "KIND_EDIT rev:5 -7"},
		"new page":          {&eventsv1.WikiEdit{Wiki: Wiki, Type: "new", RevisionId: 5, Length: size(3)}, "KIND_EDIT rev:5 3"},
		"another wiki":      {&eventsv1.WikiEdit{Wiki: "enwiki", Type: "edit", RevisionId: 5}, ""},
		"talk page":         {&eventsv1.WikiEdit{Wiki: Wiki, Type: "edit", Namespace: 1, RevisionId: 5}, ""},
		"category":          {&eventsv1.WikiEdit{Wiki: Wiki, Type: "categorize"}, ""},
		"move":              {&eventsv1.WikiEdit{Wiki: Wiki, Type: "log", LogId: 9, LogType: "move", LogAction: "move_redir", LogTarget: "B"}, "KIND_MOVE log:9 0"},
		"draft to article":  {&eventsv1.WikiEdit{Wiki: Wiki, Type: "log", Namespace: 2, LogId: 9, LogType: "move", LogTarget: "B"}, "KIND_MOVE log:9 0"},
		"draft to draft":    {&eventsv1.WikiEdit{Wiki: Wiki, Type: "log", Namespace: 2, LogId: 9, LogType: "move", LogTarget: "User:B"}, ""},
		"deletion":          {&eventsv1.WikiEdit{Wiki: Wiki, Type: "log", LogId: 9, LogType: "delete", LogAction: "delete"}, "KIND_DELETE_OR_RESTORE log:9 0"},
		"restore":           {&eventsv1.WikiEdit{Wiki: Wiki, Type: "log", LogId: 9, LogType: "delete", LogAction: "restore"}, "KIND_DELETE_OR_RESTORE log:9 0"},
		"hidden revision":   {&eventsv1.WikiEdit{Wiki: Wiki, Type: "log", LogId: 9, LogType: "delete", LogAction: "revision"}, ""},
		"another log entry": {&eventsv1.WikiEdit{Wiki: Wiki, Type: "log", LogId: 9, LogType: "block"}, ""},
	} {
		got := ""
		if change := selectChange(tt.edit); change != nil {
			got = strings.Join([]string{change.GetKind().String(), change.GetChangeKey(), formatInt(change.GetBytesChanged())}, " ")
		}

		if got != tt.want {
			t.Errorf("%s: %q, want %q", name, got, tt.want)
		}
	}
}

func TestSelectChangeKnowsBots(t *testing.T) {
	t.Parallel()

	for name, tt := range map[string]struct {
		edit *eventsv1.WikiEdit
		want bool
	}{
		"a person":                      {&eventsv1.WikiEdit{Comment: "new museum"}, false},
		"marked by the feed":            {&eventsv1.WikiEdit{Bot: true}, true},
		"only its summary says so":      {&eventsv1.WikiEdit{Comment: "Rescuing 1 sources. #IABot (v2.0.9.8)"}, true},
		"and the summary names someone": {&eventsv1.WikiEdit{Comment: "Rescuing 1 sources. #IABot (v2) ([[User:A|A]])"}, true},
	} {
		tt.edit.Wiki, tt.edit.Type, tt.edit.RevisionId = Wiki, "edit", 5

		if change := selectChange(tt.edit); change.Bot == nil || change.GetBot() != tt.want {
			t.Errorf("%s: bot = %v, want %v", name, change.Bot, tt.want)
		}
	}
}

func formatInt(n int64) string { return strconv.FormatInt(n, 10) }

// With fewer acknowledgements the loss of one broker would lose messages that
// the outbox has already marked as sent.
func TestProducersWaitForEveryReplica(t *testing.T) {
	t.Parallel()

	client, err := kgo.NewClient(ProducerOptions()...)
	if err != nil {
		t.Fatalf("NewClient() error = %v", err)
	}

	t.Cleanup(client.Close)

	if got := client.OptValue(kgo.RequiredAcks); got != kgo.AllISRAcks() {
		t.Errorf("acks = %v, want all in-sync replicas", got)
	}

	if off, ok := client.OptValue(kgo.DisableIdempotentWrite).(bool); !ok || off {
		t.Error("the producer is not idempotent")
	}
}
