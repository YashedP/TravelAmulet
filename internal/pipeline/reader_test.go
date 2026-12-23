package pipeline //nolint:testpackage // Shortens the reader's waits.

import (
	"context"
	"errors"
	"fmt"
	"maps"
	"net/http"
	"net/http/httptest"
	"slices"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/twmb/franz-go/pkg/kgo"
	"google.golang.org/protobuf/proto"

	"github.com/YashedP/TravelAmulet/internal/events/eventsv1"
)

const testWait = 5 * time.Second

var errDiskFull = errors.New("disk full")

func feedText(offset int, domain string) string {
	return fmt.Sprintf("event: message\nid: [{\"offset\":%d}]\ndata: {\"meta\":{\"id\":\"e%d\",\"domain\":%q,\"dt\":\"2026-12-23T18:38:31.428Z\","+
		"\"topic\":\"codfw\",\"offset\":%d},\"wiki\":\"enwikivoyage\",\"type\":\"edit\",\"namespace\":0,\"title\":\"Kyoto\",\"user\":\"192.0.2.1\","+
		"\"timestamp\":1798051110,\"length\":{\"old\":10,\"new\":14},\"revision\":{\"old\":1,\"new\":%d},\"log_params\":[]}\n\n",
		offset, offset, domain, offset, offset)
}

type fakeKafka struct {
	mu      sync.Mutex
	records []*kgo.Record
	err     error
}

func (f *fakeKafka) Produce(_ context.Context, record *kgo.Record, promise func(*kgo.Record, error)) {
	f.mu.Lock()
	defer f.mu.Unlock()

	if f.err == nil {
		f.records = append(f.records, record)
	}

	promise(record, f.err)
}

func (*fakeKafka) Flush(context.Context) error { return nil }

func (f *fakeKafka) offsets(t *testing.T) []int64 {
	t.Helper()
	f.mu.Lock()
	defer f.mu.Unlock()

	offsets := make([]int64, 0, len(f.records))

	for _, record := range f.records {
		var edit eventsv1.WikiEdit
		if err := proto.Unmarshal(record.Value, &edit); err != nil {
			t.Fatalf("Unmarshal() error = %v", err)
		}

		offsets = append(offsets, edit.GetFeedOffset())
	}

	return offsets
}

type fakePositions struct {
	mu    sync.Mutex
	saved Position
}

func (f *fakePositions) Load(context.Context, string) (Position, error) {
	f.mu.Lock()
	defer f.mu.Unlock()

	if f.saved.Offsets == nil {
		f.saved.Offsets = map[string]int64{}
	}

	return f.saved.clone(), nil
}

func (f *fakePositions) Save(_ context.Context, _ string, position Position) error {
	f.mu.Lock()
	defer f.mu.Unlock()

	f.saved = position.clone()

	return nil
}

// feedServer sends one body for each connection and then keeps it open. It
// records the Last-Event-ID of each.
type feedServer struct {
	*httptest.Server

	mu     sync.Mutex
	resume []string
}

func newFeedServer(t *testing.T, bodies ...string) *feedServer {
	t.Helper()

	server := &feedServer{}
	server.Server = httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		server.mu.Lock()
		connection := len(server.resume)
		server.resume = append(server.resume, r.Header.Get("Last-Event-ID"))
		server.mu.Unlock()

		if connection < len(bodies) {
			_, _ = w.Write([]byte(bodies[connection]))
		}

		if connection >= len(bodies)-1 {
			_ = http.NewResponseController(w).Flush()

			<-r.Context().Done()
		}
	}))
	t.Cleanup(server.Close)

	return server
}

func (s *feedServer) connections() []string {
	s.mu.Lock()
	defer s.mu.Unlock()

	return slices.Clone(s.resume)
}

func testReader(server *feedServer, kafka *fakeKafka, positions *fakePositions) *Reader {
	reader := NewReader(server.URL, kafka, positions)
	reader.backoff = time.Millisecond

	return reader
}

// runUntil runs the reader until done is true, and stops it as a deploy would.
func runUntil(t *testing.T, reader *Reader, done func() bool) error {
	t.Helper()

	ctx, cancel := context.WithCancel(t.Context())
	defer cancel()

	result := make(chan error, 1)

	go func() { result <- reader.Run(ctx) }()

	deadline := time.After(testWait)

	for !done() {
		select {
		case err := <-result:
			return err
		case <-deadline:
			t.Fatal("the reader did not get there in time")
		case <-time.After(time.Millisecond):
		}
	}

	cancel()

	return <-result
}

func TestReaderResumesWhereTheConnectionBroke(t *testing.T) {
	t.Parallel()

	// The first connection breaks in the middle of event 3.
	half, _, _ := strings.Cut(feedText(3, "en.wikivoyage.org"), "\"user\"")
	server := newFeedServer(t,
		feedText(1, "en.wikivoyage.org")+feedText(2, "canary")+half,
		feedText(3, "en.wikivoyage.org")+feedText(4, "en.wikivoyage.org"))
	kafka, positions := &fakeKafka{}, &fakePositions{}
	reader := testReader(server, kafka, positions)

	if err := runUntil(t, reader, func() bool { return len(kafka.offsets(t)) == 3 }); err != nil {
		t.Fatalf("Run() error = %v", err)
	}

	if got := kafka.offsets(t); !slices.Equal(got, []int64{1, 3, 4}) {
		t.Errorf("published offsets = %v, want 1, 3, 4 without the canary", got)
	}

	if got := server.connections(); !slices.Equal(got, []string{"", `[{"offset":2}]`}) {
		t.Errorf("Last-Event-ID = %q", got)
	}

	// A normal stop saves the exact position, and the next start uses it.
	if positions.saved.EventID != `[{"offset":4}]` || !maps.Equal(positions.saved.Offsets, map[string]int64{"codfw": 4}) {
		t.Errorf("saved position = %+v", positions.saved)
	}
}

func TestReaderNeverSavesWhatKafkaDoesNotHave(t *testing.T) {
	t.Parallel()

	server := newFeedServer(t, feedText(1, "en.wikivoyage.org"))
	refused := errDiskFull
	positions := &fakePositions{}
	reader := testReader(server, &fakeKafka{err: refused}, positions)
	reader.saveEvery = 0

	if err := runUntil(t, reader, func() bool { return false }); !errors.Is(err, refused) {
		t.Fatalf("Run() error = %v, want %v", err, refused)
	}

	if positions.saved.EventID != "" {
		t.Errorf("saved position = %+v, want none", positions.saved)
	}
}

func TestReaderSavesTheOlderPositionWhileRunning(t *testing.T) {
	t.Parallel()

	positions := &fakePositions{saved: Position{Offsets: map[string]int64{}}}
	reader := testReader(newFeedServer(t), &fakeKafka{}, positions)
	reader.current.Offsets, reader.saveEvery = map[string]int64{}, 0

	for offset := range 3 {
		if err := reader.handle(t.Context(), feedEvent{id: strconv.Itoa(offset), data: feedData(offset)}); err != nil {
			t.Fatalf("handle() error = %v", err)
		}
	}

	// Event 2 may still wait for the disk, so event 1 is what a restart needs.
	if positions.saved.EventID != "1" {
		t.Errorf("saved position = %q, want 1", positions.saved.EventID)
	}
}

func feedData(offset int) []byte {
	_, data, _ := strings.Cut(feedText(offset, "en.wikivoyage.org"), "data: ")

	return []byte(strings.TrimSpace(data))
}

func TestReaderBacksOffWhenAsked(t *testing.T) {
	t.Parallel()

	for _, tt := range []struct {
		status int
		header string
		want   time.Duration
	}{
		{http.StatusTooManyRequests, "", refusedReconnect},
		{http.StatusTooManyRequests, "30", 30 * time.Second},
		{http.StatusForbidden, "", refusedReconnect},
		{http.StatusBadGateway, "", 0},
	} {
		response := &http.Response{StatusCode: tt.status, Header: http.Header{"Retry-After": {tt.header}}}
		if got := retryDelay(response, refusedReconnect); got != tt.want {
			t.Errorf("retryDelay(%d, %q) = %s, want %s", tt.status, tt.header, got, tt.want)
		}
	}
}

func TestReaderLeavesASilentConnection(t *testing.T) {
	t.Parallel()

	server := newFeedServer(t)
	reader := testReader(server, &fakeKafka{}, &fakePositions{})
	reader.silence = 20 * time.Millisecond

	if err := runUntil(t, reader, func() bool { return len(server.connections()) > 1 }); err != nil {
		t.Fatalf("Run() error = %v", err)
	}
}

func TestRewindAsksForAMomentBefore(t *testing.T) {
	t.Parallel()

	for id, want := range map[string]string{
		`[{"topic":"eqiad","partition":0,"offset":-1},{"topic":"codfw","partition":0,"timestamp":1798051111429}]`: `[{"offset":-1,"partition":0,"topic":"eqiad"},{"partition":0,"timestamp":1798051106429,"topic":"codfw"}]`,
		`something new`: `something new`,
	} {
		if got := rewind(id, 5*time.Second); got != want {
			t.Errorf("rewind(%s) = %s, want %s", id, got, want)
		}
	}
}

func TestParseFeedEvent(t *testing.T) {
	t.Parallel()

	readAt := time.Unix(1798051112, 0)

	edit, canary, err := parseFeedEvent(feedData(7), readAt)
	if err != nil || canary {
		t.Fatalf("parseFeedEvent() = canary %t, error %v", canary, err)
	}

	if edit.GetLength()-edit.GetPreviousLength() != 4 || !edit.GetAnonymous() || edit.GetEditedAt().AsTime().Unix() != 1798051110 {
		t.Errorf("edit = %v", edit)
	}

	move, _, err := parseFeedEvent([]byte(`{"meta":{},"wiki":"enwikivoyage","type":"log","title":"Bombay","user":"Ann","log_id":5,`+
		`"log_type":"move","log_action":"move","log_params":{"target":"Mumbai","noredir":"0"}}`), readAt)
	if err != nil || move.GetLogTarget() != "Mumbai" || move.GetAnonymous() || move.Length != nil {
		t.Errorf("move = %v, error = %v", move, err)
	}

	for _, data := range []string{"{", `{"meta":{"domain":"x"}}`} {
		if _, _, err := parseFeedEvent([]byte(data), readAt); !errors.Is(err, errFeedEvent) {
			t.Errorf("parseFeedEvent(%q) error = %v, want errFeedEvent", data, err)
		}
	}
}
