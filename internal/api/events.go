package api

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"sync"
	"time"
)

const (
	EventStreamContentType = "text/event-stream"
	// eventWriteTimeout is how long one write may wait for a slow reader. It
	// replaces the server's limit for the whole reply, which a stream outlives.
	eventWriteTimeout = 15 * time.Second
)

// EventStream sends server-sent events. The reply starts with the first event
// or keep-alive; before that the handler can still answer with an error.
// Its methods can be called from several goroutines.
type EventStream struct {
	mu         sync.Mutex
	w          http.ResponseWriter
	controller *http.ResponseController
	started    bool
	closed     bool
	id         int
}

// NewEventStream takes over a request whose body has been read. A comment line
// goes out every keepAlive, so that no proxy closes a quiet stream. The caller
// closes the stream before its handler returns.
func NewEventStream(ctx context.Context, w http.ResponseWriter, keepAlive time.Duration) *EventStream {
	stream := &EventStream{w: w, controller: http.NewResponseController(w)}

	go stream.keepAlive(ctx, keepAlive)

	return stream
}

// Send writes one event and flushes it.
func (s *EventStream) Send(event string, data any) error {
	body, err := json.Marshal(data)
	if err != nil {
		return fmt.Errorf("encode %s event: %w", event, err)
	}

	s.mu.Lock()
	defer s.mu.Unlock()

	s.id++

	return s.write(fmt.Appendf(nil, "id: %d\nevent: %s\ndata: %s\n\n", s.id, event, body))
}

// Close stops the keep-alives and reports whether the reply has started. When it
// has, the handler can still send a last event.
func (s *EventStream) Close() bool {
	s.mu.Lock()
	defer s.mu.Unlock()

	s.closed = true

	return s.started
}

func (s *EventStream) keepAlive(ctx context.Context, interval time.Duration) {
	ticker := time.NewTicker(interval)
	defer ticker.Stop()

	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
			if !s.sendKeepAlive() {
				return
			}
		}
	}
}

func (s *EventStream) sendKeepAlive() bool {
	s.mu.Lock()
	defer s.mu.Unlock()

	return !s.closed && s.write([]byte(": keep-alive\n\n")) == nil
}

func (s *EventStream) write(body []byte) error {
	if !s.started {
		s.started = true

		header := s.w.Header()
		header.Set("Content-Type", EventStreamContentType)
		// no-transform keeps proxies from compressing, which would collect events.
		header.Set("Cache-Control", "no-store, no-transform")
		header.Set("X-Accel-Buffering", "no")
		s.w.WriteHeader(http.StatusOK)
	}

	// A test's recorder has no deadlines.
	if err := s.controller.SetWriteDeadline(time.Now().Add(eventWriteTimeout)); err != nil && !errors.Is(err, http.ErrNotSupported) {
		return fmt.Errorf("set write deadline: %w", err)
	}

	if _, err := s.w.Write(body); err != nil {
		return fmt.Errorf("write event: %w", err)
	}

	if err := s.controller.Flush(); err != nil {
		return fmt.Errorf("flush event: %w", err)
	}

	return nil
}
