package handler

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"math"
	"net/http"
	"strconv"
	"time"

	"github.com/google/uuid"

	"github.com/YashedP/TravelAmulet/internal/api"
	"github.com/YashedP/TravelAmulet/internal/model"
	"github.com/YashedP/TravelAmulet/internal/repository"
	"github.com/YashedP/TravelAmulet/internal/service"
)

// keepAliveInterval is under the 15 seconds the website asks for.
const keepAliveInterval = 10 * time.Second

type answerService interface {
	Ask(ctx context.Context, question, visitorIP string, sink service.AnswerSink) error
	Stored(ctx context.Context, id string) (*repository.StoredAnswer, error)
}

var _ answerService = (*service.AnswerService)(nil)

type AnswerHandler struct {
	answers  answerService
	resolver authClientIPResolver
}

func NewAnswerHandler(answers answerService, resolver authClientIPResolver) *AnswerHandler {
	return &AnswerHandler{answers: answers, resolver: resolver}
}

type askRequest struct {
	// Question is 1 to 400 characters after trimming.
	Question string `json:"question" maxLength:"400" minLength:"1"`
}

// APIAsk answers a question as a stream of events.
//
//	@Summary		Ask a question
//	@Description	Answers with server-sent events, each with an id, a name, and one line of JSON: `answer` (model.AnswerStart), `places` (model.AnswerPlaces), any number of `lead` (model.LeadSegment) and then `claim` (model.Claim), and `done` (model.AnswerDone). `mode` (model.AnswerModeChange) before `done` means that the model failed: drop what was written. `error` (model.AnswerFailure) ends the stream instead of `done`. Comment lines keep a quiet stream open. Open to visitors who are not signed in.
//	@Tags			answers
//	@Produce		text/event-stream
//	@Param			request	body	askRequest	true	"Question"
//	@Security		CSRFToken
//	@Success		200	{string}	string	"The events"
//	@Failure		400	{object}	api.Problem
//	@Failure		403	{object}	api.Problem
//	@Failure		422	{object}	api.Problem
//	@Failure		429	{object}	api.Problem
//	@Failure		500	{object}	api.Problem
//	@Failure		503	{object}	api.Problem
//	@Router			/v1/answers [post]
func (h *AnswerHandler) APIAsk(w http.ResponseWriter, r *http.Request) error {
	var body askRequest
	if err := api.DecodeJSON(r, &body); err != nil {
		return err //nolint:wrapcheck
	}

	question, err := service.CleanQuestion(body.Question)
	if err != nil {
		return questionProblem(err)
	}

	stream := api.NewEventStream(r.Context(), w, keepAliveInterval)
	err = h.answers.Ask(r.Context(), question, h.resolver.Resolve(r), stream)
	started := stream.Close()

	switch {
	case err == nil:
		return nil
	case r.Context().Err() != nil:
		return nil //nolint:nilerr // Nobody reads any more, and a visitor who leaves is not an error.
	case !started:
		return askProblem(w, r, err)
	}

	slog.ErrorContext(r.Context(), "answer stream ended with an error", "error", err)

	failure := model.AnswerFailure{Code: "internal_error", Title: "Internal server error", Status: http.StatusInternalServerError}
	if errors.Is(err, service.ErrSearchUnavailable) {
		failure = model.AnswerFailure{Code: "search_unavailable", Title: "Search unavailable", Status: http.StatusServiceUnavailable}
	}

	if err := stream.Send("error", failure); err != nil {
		slog.DebugContext(r.Context(), "error event not sent", "error", err)
	}

	return nil
}

func askProblem(w http.ResponseWriter, r *http.Request, err error) error {
	if limited, ok := errors.AsType[*service.RateLimitedError](err); ok {
		w.Header().Set("Retry-After", strconv.Itoa(max(1, int(math.Ceil(limited.RetryAfter.Seconds())))))

		return api.RateLimited("Too many questions in a short time. Try again later.") //nolint:wrapcheck
	}

	if errors.Is(err, service.ErrSearchUnavailable) {
		slog.WarnContext(r.Context(), "question not answered", "error", err)

		return searchUnavailable()
	}

	return fmt.Errorf("answer question: %w", err)
}

func searchUnavailable() error {
	return api.Error( //nolint:wrapcheck // Already the client-safe problem.
		http.StatusServiceUnavailable,
		"search_unavailable",
		"Search unavailable",
		"Search does not work right now. Try again shortly.",
	)
}

func questionProblem(err error) error {
	message := "Question has characters that are not text."

	switch {
	case errors.Is(err, service.ErrQuestionEmpty):
		message = "Question is required."
	case errors.Is(err, service.ErrQuestionTooLong):
		message = fmt.Sprintf("Question must be at most %d characters.", service.MaxQuestionLength)
	}

	return api.Validation(map[string]string{"question": message}) //nolint:wrapcheck
}

// APIGet returns a finished answer in one piece.
//
//	@Summary		Read an answer again
//	@Description	Returns a finished answer for reloads and shared links. Answers are kept for three days by default. A stream that broke off leaves no answer.
//	@Tags			answers
//	@Produce		json
//	@Param			id	path		string	true	"Answer ID"
//	@Success		200	{object}	model.Answer
//	@Failure		404	{object}	api.Problem
//	@Failure		500	{object}	api.Problem
//	@Failure		503	{object}	api.Problem
//	@Router			/v1/answers/{id} [get]
func (h *AnswerHandler) APIGet(w http.ResponseWriter, r *http.Request) error {
	id := r.PathValue("id")
	if uuid.Validate(id) != nil {
		return answerNotFound()
	}

	answer, err := h.answers.Stored(r.Context(), id)
	if errors.Is(err, repository.ErrAnswerNotFound) {
		return answerNotFound()
	}

	if err != nil {
		return fmt.Errorf("read answer: %w", err)
	}

	// An answer never changes. The time is short because it expires.
	w.Header().Set("Cache-Control", "private, max-age=300")
	api.WriteJSON(r.Context(), w, http.StatusOK, json.RawMessage(answer.Body))

	return nil
}

func answerNotFound() error {
	return api.Error(http.StatusNotFound, "answer_not_found", "Answer not found", "There is no such answer, or it has expired.") //nolint:wrapcheck
}
