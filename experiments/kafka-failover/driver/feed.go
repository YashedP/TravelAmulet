//go:build failover

package main

import (
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"sync"
	"time"

	"github.com/twmb/franz-go/pkg/kgo"
	"google.golang.org/protobuf/proto"

	"github.com/YashedP/TravelAmulet/internal/events/eventsv1"
	"github.com/YashedP/TravelAmulet/internal/pipeline"
)

const (
	// oursEvery is how many events there are for each edit of an article. The
	// real feed has one in six thousand, which would test nothing here.
	oursEvery  = 4
	otherPages = 50
)

// emission is one event of the feed. DueMS is when it should have been sent, so
// a feed that had to wait for the reader counts as delay.
type emission struct {
	ID    int64  `json:"id"`
	Title string `json:"title"`
	Ours  bool   `json:"ours"`
	DueMS int64  `json:"due_ms"`
}

// acknowledgement is Kafka's answer to one event.
type acknowledgement struct {
	ID        int64  `json:"id"`
	Partition int32  `json:"partition"`
	SentMS    int64  `json:"sent_ms"`
	AtMS      int64  `json:"at_ms"`
	Error     string `json:"error,omitempty"`
}

// feed serves made-up events in the form of Wikimedia's feed, and runs the
// pipeline's own reader on them, with the pipeline's own settings for sending.
func feed(ctx context.Context, args []string) error {
	flags := flag.NewFlagSet("feed", flag.ExitOnError)
	base := flags.Int64("base", 0, "the number before the first event")
	seconds := flags.Int("seconds", 60, "")
	rate := flags.Int("rate", 40, "events a second")
	out := flags.String("out", "", "a folder for what was sent and acknowledged")
	_ = flags.Parse(args)

	database, err := openDatabase(ctx)
	if err != nil {
		return err
	}
	defer database.Close()

	var titles []string
	if err := database.SelectContext(ctx, &titles, `SELECT title FROM article_sources ORDER BY page_id`); err != nil {
		return err
	}

	if len(titles) == 0 {
		return errors.New("there are no articles: run prepare")
	}

	// The pipeline is silent while Kafka does not answer. This logger is not, so
	// that the report can say what Kafka answered.
	options := append([]kgo.Opt{
		brokers(), kgo.ClientID("failover-feed"),
		kgo.WithLogger(kgo.BasicLogger(os.Stderr, kgo.LogLevelInfo, func() string { return time.Now().UTC().Format("15:04:05.000 ") })),
	}, pipeline.ProducerOptions()...)

	client, err := kgo.NewClient(options...)
	if err != nil {
		return err
	}
	defer client.Close()

	emissions, err := os.Create(filepath.Join(*out, "emitted.jsonl"))
	if err != nil {
		return err
	}
	defer emissions.Close()

	acks, err := os.Create(filepath.Join(*out, "acked.jsonl"))
	if err != nil {
		return err
	}
	defer acks.Close()

	ctx, finish := context.WithCancel(ctx)
	defer finish()

	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		return err
	}

	var once sync.Once

	server := &http.Server{ReadHeaderTimeout: time.Second, Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		first := false
		once.Do(func() { first = true })

		if !first {
			// The reader is back, so it has read everything there was.
			finish()

			return
		}

		w.Header().Set("Content-Type", "text/event-stream")

		lines := json.NewEncoder(emissions)
		start := time.Now()

		for i := range int64(*seconds * *rate) {
			due := start.Add(time.Duration(i) * time.Second / time.Duration(*rate))
			select {
			case <-r.Context().Done():
				return
			case <-time.After(time.Until(due)):
			}

			event := emission{ID: *base + i, Title: fmt.Sprintf("Seite %d", i%otherPages), DueMS: due.UnixMilli()}
			if i%oursEvery == 0 {
				event.Ours, event.Title = true, titles[i/oursEvery%int64(len(titles))]
			}

			// Before the event itself: one that was only begun must count as missing.
			_ = lines.Encode(event)

			if _, err := w.Write(event.serverSent(*base)); err != nil {
				return
			}

			_ = http.NewResponseController(w).Flush()
		}
	})}
	go func() { _ = server.Serve(listener) }()

	defer server.Close()

	recorder := &recorder{client: client, lines: json.NewEncoder(acks)}
	reader := pipeline.NewReader("http://"+listener.Addr().String(), recorder, pipeline.NewPositionStore(database))

	return reader.Run(ctx)
}

func (e emission) serverSent(base int64) []byte {
	wiki := "dewiki"
	if e.Ours {
		wiki = pipeline.Wiki
	}

	id, _ := json.Marshal([]map[string]any{{"topic": "failover", "partition": 0, "timestamp": e.DueMS}})
	data, _ := json.Marshal(map[string]any{
		"meta": map[string]any{
			"id": fmt.Sprint(e.ID), "domain": wiki, "dt": time.UnixMilli(e.DueMS).UTC(),
			// A name for each run, because each begins to count again.
			"topic": fmt.Sprintf("failover-%d", base), "offset": e.ID - base,
		},
		"wiki": wiki, "type": "edit", "namespace": 0, "title": e.Title, "user": "Somebody", "timestamp": e.DueMS / 1000,
		"revision": map[string]any{"old": e.ID - 1, "new": e.ID}, "length": map[string]any{"old": 1, "new": 2},
	})

	return fmt.Appendf(nil, "id: %s\ndata: %s\n\n", id, data)
}

// recorder notes when Kafka acknowledged each event of the reader.
type recorder struct {
	client *kgo.Client
	mutex  sync.Mutex
	lines  *json.Encoder
}

func (r *recorder) Flush(ctx context.Context) error { return r.client.Flush(ctx) }

func (r *recorder) Produce(ctx context.Context, record *kgo.Record, promise func(*kgo.Record, error)) {
	var edit eventsv1.WikiEdit

	_ = proto.Unmarshal(record.Value, &edit)
	sent := time.Now()

	r.client.Produce(ctx, record, func(record *kgo.Record, err error) {
		line := acknowledgement{ID: edit.GetRevisionId(), Partition: record.Partition, SentMS: sent.UnixMilli(), AtMS: time.Now().UnixMilli()}
		if err != nil {
			line.Error = err.Error()
		}

		r.mutex.Lock()
		_ = r.lines.Encode(line)
		r.mutex.Unlock()

		promise(record, err)
	})
}
