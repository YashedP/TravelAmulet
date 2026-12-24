package aiservice

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"time"

	"github.com/YashedP/TravelAmulet/internal/model"
	"github.com/YashedP/TravelAmulet/internal/timestamp"
)

// docs/internal-api.md is the contract this file implements.
const (
	answersPath = "/v3/answers"
	// previousAnswersPath is for an AI service that is one release behind. It sends no "candidates".
	previousAnswersPath = "/v2/answers"
	versionTimeout      = time.Second
	// maxSilence is how long the stream may be quiet. The contract asks for a
	// comment line at least every 10 seconds.
	maxSilence = 25 * time.Second
)

var (
	// ErrNoAnswers reports that this version of the AI service cannot write
	// answers. Search still works.
	ErrNoAnswers = errors.New("ai service has no answers endpoint")
	// ErrMalformed reports an answer that breaks the contract.
	ErrMalformed = errors.New("malformed answer")
	// ErrSilent reports a stream that said nothing for too long.
	ErrSilent = errors.New("ai service went silent")
)

// AnswerRequest asks for an answer. Write false asks for search results only.
type AnswerRequest struct {
	Question string `json:"question"`
	Write    bool   `json:"write"`
}

// AnswerStart is the event "start".
type AnswerStart struct {
	Mode     model.AnswerMode   `json:"mode"`
	Reason   *model.LimitReason `json:"reason"`
	ResetsAt *timestamp.Time    `json:"resets_at"`
	Month    *int               `json:"month"`
	Phrases  []model.Phrase     `json:"phrases"`
	Needs    []model.Need       `json:"needs"`
}

// FoundPlace is a ranked place. PlaceID is the database's id, such as "wv-19798".
type FoundPlace struct {
	PlaceID string        `json:"place_id"`
	Matches []model.Match `json:"matches"`
}

// FoundPassage is a passage. The last three fields are for the source "advisory".
type FoundPassage struct {
	ID          string              `json:"id"`
	Source      model.PassageSource `json:"source"`
	PlaceID     string              `json:"place_id"`
	SectionPath string              `json:"section_path"`
	Text        string              `json:"text"`
	Country     string              `json:"country"`
	URL         string              `json:"url"`
	IssuedAt    timestamp.Time      `json:"issued_at"`
}

// AnswerPlaces is the event "places", and the event "candidates".
type AnswerPlaces struct {
	Places   []FoundPlace   `json:"places"`
	Passages []FoundPassage `json:"passages"`
}

// AnswerVersions names what produced an answer.
type AnswerVersions struct {
	Prompt *string `json:"prompt_version"`
	Model  *string `json:"model"`
	Index  *int64  `json:"index_version"`
}

// AnswerDone is the event "done".
type AnswerDone struct {
	model.AnswerDone

	Versions AnswerVersions `json:"versions"`
	// LeftOut names the stages that the search went on without, because they
	// were too slow or failed: "words", "vectors", or "rerank".
	LeftOut []string `json:"left_out"`
}

// AnswerFailure is the event "error".
type AnswerFailure struct {
	Code string `json:"code"`
}

// AnswerEvent is one event of the stream. Exactly one field is set.
type AnswerEvent struct {
	Start      *AnswerStart
	Candidates *AnswerPlaces
	Places     *AnswerPlaces
	Lead       *model.LeadSegment
	Claim      *model.Claim
	Mode       *model.AnswerModeChange
	Done       *AnswerDone
	Error      *AnswerFailure
}

// AnswerStream is an answer that is being written. Close it.
type AnswerStream struct {
	events  *eventReader
	body    io.Closer
	silence *time.Timer
	cancel  context.CancelCauseFunc
	ctx     context.Context //nolint:containedctx // Holds why the request was cancelled.
}

// Answer asks a question. Cancelling ctx or closing the stream ends the request.
func (c *Client) Answer(ctx context.Context, question AnswerRequest) (*AnswerStream, error) {
	stream, err := c.answer(ctx, answersPath, question)
	if errors.Is(err, ErrNoAnswers) {
		return c.answer(ctx, previousAnswersPath, question)
	}

	return stream, err
}

func (c *Client) answer(ctx context.Context, path string, question AnswerRequest) (*AnswerStream, error) {
	ctx, cancel := context.WithCancelCause(ctx)
	silence := time.AfterFunc(c.maxSilence, func() { cancel(ErrSilent) })

	response, err := c.post(ctx, path, "text/event-stream", question) //nolint:bodyclose // The stream closes it.
	if err != nil {
		silence.Stop()

		cause := context.Cause(ctx)

		cancel(nil)

		return nil, fmt.Errorf("%w: answer: %w", ErrUnavailable, errors.Join(err, cause))
	}

	stream := &AnswerStream{body: response.Body, silence: silence, cancel: cancel, ctx: ctx}
	stream.events = newEventReader(response.Body, func() { silence.Reset(c.maxSilence) })

	switch response.StatusCode {
	case http.StatusOK:
		return stream, nil
	case http.StatusNotFound, http.StatusMethodNotAllowed, http.StatusNotImplemented:
		stream.Close()

		return nil, ErrNoAnswers
	case http.StatusGatewayTimeout:
		stream.Close()

		return nil, fmt.Errorf("%w: answer", ErrTimeout)
	default:
		stream.Close()

		return nil, fmt.Errorf("%w: answer: %w: %d", ErrUnavailable, errUnexpectedStatus, response.StatusCode)
	}
}

// Next waits for the next event. A stream that ends before "done" or "error"
// gives io.ErrUnexpectedEOF.
func (s *AnswerStream) Next() (AnswerEvent, error) {
	name, data, err := s.events.next()
	if err != nil {
		if errors.Is(err, ErrMalformed) {
			return AnswerEvent{}, err
		}

		if errors.Is(err, io.EOF) {
			err = io.ErrUnexpectedEOF
		}

		// Of a cancelled request, the reason says more than "context canceled".
		return AnswerEvent{}, fmt.Errorf("%w: read answer: %w", ErrUnavailable, errors.Join(err, context.Cause(s.ctx)))
	}

	return decodeEvent(name, data)
}

// Close ends the request.
func (s *AnswerStream) Close() {
	s.silence.Stop()
	s.cancel(nil)
	_ = s.body.Close()
}

func decodeEvent(name string, data []byte) (AnswerEvent, error) {
	var (
		event AnswerEvent
		into  any
	)

	switch name {
	case "start":
		event.Start = &AnswerStart{}
		into = event.Start
	case "candidates":
		event.Candidates = &AnswerPlaces{}
		into = event.Candidates
	case "places":
		event.Places = &AnswerPlaces{}
		into = event.Places
	case "lead":
		event.Lead = &model.LeadSegment{}
		into = event.Lead
	case "claim":
		event.Claim = &model.Claim{}
		into = event.Claim
	case "mode":
		event.Mode = &model.AnswerModeChange{}
		into = event.Mode
	case "done":
		event.Done = &AnswerDone{}
		into = event.Done
	case "error":
		event.Error = &AnswerFailure{}
		into = event.Error
	default:
		return AnswerEvent{}, fmt.Errorf("%w: unknown event", ErrMalformed)
	}

	// "null" would decode without an error and say nothing.
	if bytes.Equal(bytes.TrimSpace(data), []byte("null")) {
		return AnswerEvent{}, fmt.Errorf("%w: empty %s", ErrMalformed, name)
	}

	if err := json.Unmarshal(data, into); err != nil {
		return AnswerEvent{}, fmt.Errorf("%w: %s: %w", ErrMalformed, name, err)
	}

	return event, nil
}

// AnswerVersion asks which prompt and model would write the next answer.
func (c *Client) AnswerVersion(ctx context.Context) (AnswerVersions, error) {
	versions, err := c.answerVersion(ctx, answersPath)
	if errors.Is(err, ErrNoAnswers) {
		return c.answerVersion(ctx, previousAnswersPath)
	}

	return versions, err
}

func (c *Client) answerVersion(ctx context.Context, path string) (AnswerVersions, error) {
	var versions AnswerVersions

	status, err := c.getJSON(ctx, path+"/version", versionTimeout, &versions)

	switch {
	case err != nil:
		return AnswerVersions{}, fmt.Errorf("%w: answer version: %w", ErrUnavailable, err)
	case status == http.StatusNotFound:
		return AnswerVersions{}, ErrNoAnswers
	case status != http.StatusOK:
		return AnswerVersions{}, fmt.Errorf("%w: answer version: %w: %d", ErrUnavailable, errUnexpectedStatus, status)
	}

	return versions, nil
}
