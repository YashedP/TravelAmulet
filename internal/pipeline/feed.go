// Package pipeline is the Go half of the live updates: reading Wikimedia's feed,
// choosing and fetching the Wikivoyage articles that changed, and handing them
// to the Python worker. docs/live-updates.md explains the flow and what each
// part promises.
package pipeline

import (
	"bufio"
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/netip"
	"strings"
	"time"

	"google.golang.org/protobuf/types/known/timestamppb"

	"github.com/YashedP/TravelAmulet/internal/events/eventsv1"
)

const (
	// maxFeedLine is far above the largest event seen, about 30 KB.
	maxFeedLine = 4 << 20
	// canaryDomain marks the artificial events Wikimedia sends so that a quiet
	// feed can be told from a broken one.
	canaryDomain = "canary"
	// temporaryAccount begins the name MediaWiki gives an editor who is not
	// signed in, such as "~2026-12345-67".
	temporaryAccount = "~2"
)

var errFeedEvent = errors.New("unusable feed event")

// feedEvent is one server-sent event.
type feedEvent struct {
	id   string
	data []byte
}

// feedScanner splits a text/event-stream into its events.
type feedScanner struct {
	lines *bufio.Scanner
}

func newFeedScanner(stream io.Reader) *feedScanner {
	lines := bufio.NewScanner(stream)
	lines.Buffer(make([]byte, 0, 64<<10), maxFeedLine) //nolint:mnd // The scanner's own starting size.

	return &feedScanner{lines: lines}
}

// next returns the next event with data, or io.EOF. An event that the
// connection cut off is not returned.
func (s *feedScanner) next() (feedEvent, error) {
	var event feedEvent

	for s.lines.Scan() {
		line := s.lines.Bytes()

		if len(line) == 0 {
			if len(event.data) > 0 {
				return event, nil
			}

			continue
		}

		name, value, _ := bytes.Cut(line, []byte(":"))
		value = bytes.TrimPrefix(value, []byte(" "))

		switch string(name) {
		case "id":
			event.id = string(value)
		case "data":
			if event.data != nil {
				event.data = append(event.data, '\n')
			}

			event.data = append(event.data, value...)
		}
	}

	if err := s.lines.Err(); err != nil {
		return feedEvent{}, fmt.Errorf("read feed: %w", err)
	}

	return feedEvent{}, io.EOF
}

// recentChange is what we read of Wikimedia's mediawiki/recentchange schema.
type recentChange struct {
	Meta struct {
		ID     string    `json:"id"`
		Domain string    `json:"domain"`
		Time   time.Time `json:"dt"`
		Topic  string    `json:"topic"`
		Offset int64     `json:"offset"`
	} `json:"meta"`
	Wiki      string `json:"wiki"`
	Type      string `json:"type"`
	Namespace int32  `json:"namespace"`
	Title     string `json:"title"`
	Comment   string `json:"comment"`
	User      string `json:"user"`
	Bot       bool   `json:"bot"`
	Minor     bool   `json:"minor"`
	Timestamp int64  `json:"timestamp"`
	Length    struct {
		Old *int64 `json:"old"`
		New *int64 `json:"new"`
	} `json:"length"`
	Revision struct {
		Old int64 `json:"old"`
		New int64 `json:"new"`
	} `json:"revision"`
	LogID     int64  `json:"log_id"`
	LogType   string `json:"log_type"`
	LogAction string `json:"log_action"`
	// An object, or an empty list when there is nothing to say.
	LogParams json.RawMessage `json:"log_params"`
}

// parseFeedEvent turns an event's JSON into our message. canary is true for an
// artificial event, which has a place in the feed and nothing else.
func parseFeedEvent(data []byte, readAt time.Time) (*eventsv1.WikiEdit, bool, error) {
	var change recentChange
	if err := json.Unmarshal(data, &change); err != nil {
		return nil, false, fmt.Errorf("%w: %w", errFeedEvent, err)
	}

	canary := change.Meta.Domain == canaryDomain
	if !canary && (change.Wiki == "" || change.Type == "") {
		return nil, false, fmt.Errorf("%w: no wiki or type", errFeedEvent)
	}

	var move struct {
		Target string `json:"target"`
	}
	if bytes.HasPrefix(change.LogParams, []byte("{")) {
		// Other log types reuse the name for other things. Only a move's matters.
		_ = json.Unmarshal(change.LogParams, &move)
	}

	editedAt := time.Unix(change.Timestamp, 0)
	if change.Timestamp == 0 {
		editedAt = change.Meta.Time
	}

	return &eventsv1.WikiEdit{
		EventId:            change.Meta.ID,
		Wiki:               change.Wiki,
		Type:               change.Type,
		Namespace:          change.Namespace,
		Title:              strings.ToValidUTF8(change.Title, "\uFFFD"),
		RevisionId:         change.Revision.New,
		PreviousRevisionId: change.Revision.Old,
		Length:             change.Length.New,
		PreviousLength:     change.Length.Old,
		Comment:            strings.ToValidUTF8(change.Comment, "\uFFFD"),
		Minor:              change.Minor,
		Bot:                change.Bot,
		Anonymous:          isAnonymous(change.User),
		LogId:              change.LogID,
		LogType:            change.LogType,
		LogAction:          change.LogAction,
		LogTarget:          move.Target,
		EditedAt:           timestamppb.New(editedAt),
		ReadAt:             timestamppb.New(readAt),
		FeedTopic:          change.Meta.Topic,
		FeedOffset:         change.Meta.Offset,
	}, canary, nil
}

func isAnonymous(user string) bool {
	_, err := netip.ParseAddr(user)

	return err == nil || strings.HasPrefix(user, temporaryAccount)
}
