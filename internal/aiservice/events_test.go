//nolint:testpackage // Tests the unexported reader.
package aiservice

import (
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func TestEventReader(t *testing.T) {
	t.Parallel()

	stream := ": comment\n\nevent: a\r\ndata: 1\r\n\r\n\n" +
		"id: 9\nretry: 5\nevent:b\ndata:{\ndata: }\n\n" +
		"data\n\nevent: cut\ndata: 2"
	lines := 0
	reader := newEventReader(strings.NewReader(stream), func() { lines++ })

	for _, want := range [][2]string{{"a", "1"}, {"b", "{\n}"}, {"", ""}} {
		name, data, err := reader.next()
		if err != nil || name != want[0] || string(data) != want[1] {
			t.Fatalf("event = %q %q %v, want %q", name, data, err, want)
		}
	}

	if _, _, err := reader.next(); !errors.Is(err, io.EOF) {
		t.Fatalf("cut event: error = %v, want io.EOF", err)
	}

	if lines == 0 {
		t.Error("comments and fields did not count as a sign of life")
	}

	for name, large := range map[string]string{
		"one line":   "data: " + strings.Repeat("x", maxEventBytes+1),
		"many lines": strings.Repeat("data: "+strings.Repeat("x", 1000)+"\n", maxEventBytes/1000+1),
	} {
		if _, _, err := newEventReader(strings.NewReader(large), func() {}).next(); !errors.Is(err, ErrMalformed) {
			t.Errorf("%s: error = %v, want ErrMalformed", name, err)
		}
	}
}

// Comments keep a quiet stream alive, and silence ends it.
func TestAnswerEndsASilentStream(t *testing.T) {
	t.Parallel()

	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		for range 6 {
			_, _ = io.WriteString(w, ": still here\n\n")
			_ = http.NewResponseController(w).Flush()

			time.Sleep(50 * time.Millisecond)
		}

		_, _ = io.WriteString(w, "event: lead\ndata: {\"index\":0,\"text\":\"x\",\"cite\":null}\n\n")
		_ = http.NewResponseController(w).Flush()

		<-r.Context().Done()
	}))
	t.Cleanup(server.Close)

	stream, err := NewClient(server.URL).WithMaxSilence(200*time.Millisecond).Answer(t.Context(), AnswerRequest{})
	if err != nil {
		t.Fatalf("Answer() error = %v", err)
	}

	defer stream.Close()

	if event, err := stream.Next(); err != nil || event.Lead == nil {
		t.Fatalf("event = %+v, %v", event, err)
	}

	if _, err := stream.Next(); !errors.Is(err, ErrSilent) || !errors.Is(err, ErrUnavailable) {
		t.Fatalf("error = %v, want ErrSilent", err)
	}
}
