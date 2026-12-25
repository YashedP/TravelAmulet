package service

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"slices"
	"strings"
	"time"

	"github.com/YashedP/TravelAmulet/internal/aiservice"
	"github.com/YashedP/TravelAmulet/internal/model"
)

const (
	maxPlaces        = 5
	maxNeeds         = 5
	searchPassages   = 3
	monthsInYear     = 12
	brokenByAI       = "ai service broke the answer contract"
	fallbackToSearch = "answer not written; showing search results"
)

var (
	errClientGone    = errors.New("visitor left")
	errAnswerTimeout = errors.New("answer took too long")
)

func clientGone(err error) error {
	return fmt.Errorf("%w: %w", errClientGone, err)
}

func broken(why string) error {
	return fmt.Errorf("%w: %s", aiservice.ErrMalformed, why)
}

// answerWork is one answer while it is made. It passes on what the AI service
// sends after checking it, and keeps it for storage.
type answerWork struct {
	service  *AnswerService
	sink     AnswerSink
	key      []byte
	mayWrite bool
	// unattended work has no visitor who waits, so it is not in the numbers that say how long they do.
	unattended bool

	answer     model.Answer
	versions   model.AnswerVersions
	slugs      map[string]string
	begun      time.Time
	placesSent bool
	// candidates is what search found, sent before the model has chosen. Nil when it was not.
	candidates *model.AnswerPlaces
	// usedModel stays true when the model failed later.
	usedModel bool
	// complete is false when a climate, an advisory, or a part of the search was missing for now.
	complete bool
}

func (w *answerWork) run(ctx context.Context) error {
	w.begun = time.Now()

	limited, cancel := context.WithTimeoutCause(ctx, w.service.settings.Timeout, errAnswerTimeout)
	defer cancel()

	stream, err := w.service.ai.Answer(limited, aiservice.AnswerRequest{Question: w.answer.Question, Write: w.mayWrite})
	if errors.Is(err, aiservice.ErrNoAnswers) {
		err = w.search(limited)
		if err != nil {
			return w.fail(ctx, err)
		}

		return nil
	}

	if err != nil {
		return w.fail(ctx, err)
	}

	defer stream.Close()

	for {
		event, err := stream.Next()
		if err == nil {
			err = w.take(limited, event)
		}

		if err != nil {
			return w.fail(ctx, err)
		}

		if event.Done != nil {
			return nil
		}
	}
}

// fail ends an answer that broke. With places on the screen it becomes search
// results; without them there is nothing to show. ctx is the visitor's, without
// the time limit.
func (w *answerWork) fail(ctx context.Context, cause error) error {
	if errors.Is(cause, errClientGone) {
		return cause
	}

	if ctx.Err() != nil {
		return clientGone(ctx.Err())
	}

	if errors.Is(cause, aiservice.ErrMalformed) {
		slog.ErrorContext(ctx, brokenByAI, "error", cause)
	}

	if !w.placesSent {
		if w.candidates == nil {
			return unanswered(cause)
		}

		// The visitor is reading what search found already, and that stays.
		w.answer.AnswerPlaces = *w.candidates
		if err := w.send("places", w.answer.AnswerPlaces); err != nil {
			return err
		}

		w.placesSent = true
	}

	slog.WarnContext(ctx, fallbackToSearch, "error", cause)

	if w.answer.Mode == model.AnswerModeWritten {
		if err := w.stopWriting(model.AnswerModeChange{Reason: model.LimitReasonModelUnavailable}); err != nil {
			return err
		}
	}

	return w.finish(ctx, model.AnswerDone{Outcome: model.AnswerOutcomeAnswered})
}

func unanswered(cause error) error {
	if tookTooLong(cause) {
		return fmt.Errorf("%w: %w", ErrSearchTimeout, cause)
	}

	return fmt.Errorf("%w: %w", ErrSearchUnavailable, cause)
}

func tookTooLong(cause error) bool {
	return errors.Is(cause, aiservice.ErrTimeout) || errors.Is(cause, aiservice.ErrSilent) || errors.Is(cause, errAnswerTimeout)
}

// search answers without the model, for an AI service that cannot write yet.
func (w *answerWork) search(ctx context.Context) error {
	reason := model.LimitReasonModelUnavailable
	if err := w.start(&aiservice.AnswerStart{Mode: model.AnswerModeSearchOnly, Reason: &reason}); err != nil {
		return err
	}

	found, index, err := w.service.ai.Search(ctx, w.answer.Question, maxPlaces, searchPassages)
	if err != nil {
		return fmt.Errorf("search: %w", err)
	}

	w.versions.Index = index

	if len(found.Places) == 0 {
		return w.finish(ctx, model.AnswerDone{Outcome: model.AnswerOutcomeNoInformation})
	}

	if err := w.sendPlaces(ctx, &found); err != nil {
		if errors.Is(err, errNoSuchPlaces) {
			return w.finish(ctx, model.AnswerDone{Outcome: model.AnswerOutcomeNoInformation})
		}

		return err
	}

	return w.finish(ctx, model.AnswerDone{Outcome: model.AnswerOutcomeAnswered})
}

// take checks one event and passes it on.
func (w *answerWork) take(ctx context.Context, event aiservice.AnswerEvent) error {
	if (event.Start != nil) != (w.answer.Mode == "") && event.Error == nil {
		return broken("start must be the first event, once")
	}

	switch {
	case event.Start != nil:
		return w.start(event.Start)
	case event.Candidates != nil:
		if w.answer.Mode != model.AnswerModeWritten || w.candidates != nil || w.placesSent || !validCount(event.Candidates) {
			return broken("candidates must come once, before the places of a written answer, with 1 to 5 places")
		}

		return w.sendCandidates(ctx, event.Candidates)
	case event.Places != nil:
		if w.placesSent || !validCount(event.Places) {
			return broken("places must come once, with 1 to 5 places")
		}

		return w.sendPlaces(ctx, event.Places)
	case event.Lead != nil:
		return w.lead(event.Lead)
	case event.Claim != nil:
		return w.claim(event.Claim)
	case event.Mode != nil:
		if !w.writing() || !validFallback(event.Mode) {
			return broken("mode must turn a written answer with places into search results")
		}

		return w.stopWriting(*event.Mode)
	case event.Done != nil:
		return w.done(ctx, event.Done)
	default:
		return reported(event.Error)
	}
}

func reported(failure *aiservice.AnswerFailure) error {
	code := failureCode(failure)
	if code == failureTimeout {
		return fmt.Errorf("%w: it reported %q", aiservice.ErrTimeout, code)
	}

	return fmt.Errorf("%w: it reported %q", aiservice.ErrUnavailable, code)
}

// failureCode keeps free text of another service out of the logs.
func failureCode(failure *aiservice.AnswerFailure) string {
	switch failure.Code {
	case "search_unavailable", failureTimeout, "internal":
		return failure.Code
	default:
		return "unknown"
	}
}

func (w *answerWork) writing() bool {
	return w.answer.Mode == model.AnswerModeWritten && w.placesSent
}

func (w *answerWork) start(start *aiservice.AnswerStart) error {
	head := &w.answer.AnswerHead

	switch {
	case start.Mode == model.AnswerModeWritten && w.mayWrite:
		start.Reason, start.ResetsAt = nil, nil
	case start.Mode == model.AnswerModeSearchOnly && !w.mayWrite:
		reason := model.LimitReasonVisitor
		start.Reason, start.ResetsAt = &reason, nextMidnight(w.begun)
	case start.Mode == model.AnswerModeSearchOnly && start.Reason != nil && *start.Reason == model.LimitReasonDaily:
		if start.ResetsAt == nil {
			return broken("daily_limit needs resets_at")
		}
	case start.Mode == model.AnswerModeSearchOnly && start.Reason != nil && *start.Reason == model.LimitReasonModelUnavailable:
		start.ResetsAt = nil
	default:
		return broken("start has a wrong mode or reason")
	}

	if start.Month != nil && (*start.Month < 1 || *start.Month > monthsInYear) || !validNeeds(start.Needs) {
		return broken("start has a wrong month or need")
	}

	head.Reason = start.Reason
	head.ResetsAt = start.ResetsAt
	head.Month = start.Month
	head.Phrases = checkedPhrases(head.Question, start)

	if len(start.Needs) > 0 {
		head.Needs = start.Needs
	}

	if head.Month == nil && start.Mode == model.AnswerModeSearchOnly {
		head.Month = monthIn(head.Question)
	}

	head.Mode = start.Mode
	w.usedModel = start.Mode == model.AnswerModeWritten

	return w.send("answer", model.AnswerStart{AnswerHead: *head, ExpiresAt: w.service.expiry(&w.answer)})
}

func validCount(found *aiservice.AnswerPlaces) bool {
	return len(found.Places) > 0 && len(found.Places) <= maxPlaces
}

// sendCandidates shows what search found while the model still chooses. The
// answer does without them when they cannot be prepared.
func (w *answerWork) sendCandidates(ctx context.Context, found *aiservice.AnswerPlaces) error {
	places, err := w.service.places.Hydrate(ctx, found)
	if err != nil {
		slog.WarnContext(ctx, "candidates not shown", "error", err)

		return nil
	}

	if err := w.send("candidates", places.AnswerPlaces); err != nil {
		return err
	}

	w.candidates = &places.AnswerPlaces
	w.complete = places.Complete

	if !w.unattended {
		seconds := time.Since(w.begun).Seconds()
		w.service.metrics.candidates.Record(ctx, seconds)
		w.service.metrics.first.Record(ctx, seconds)
	}

	return nil
}

func (w *answerWork) sendPlaces(ctx context.Context, found *aiservice.AnswerPlaces) error {
	places, err := w.service.places.Hydrate(ctx, found)
	if err != nil {
		return fmt.Errorf("prepare places: %w", err)
	}

	w.slugs = places.Slugs
	w.complete = places.Complete
	w.answer.AnswerPlaces = places.AnswerPlaces

	if err := w.send("places", places.AnswerPlaces); err != nil {
		return err
	}

	w.placesSent = true

	if !w.unattended {
		seconds := time.Since(w.begun).Seconds()
		w.service.metrics.places.Record(ctx, seconds)

		if w.candidates == nil {
			w.service.metrics.first.Record(ctx, seconds)
		}
	}

	return nil
}

func (w *answerWork) lead(segment *model.LeadSegment) error {
	if !w.writing() || len(w.answer.Claims) > 0 || segment.Index != len(w.answer.Lead) || segment.Text == "" {
		return broken("lead is out of order or empty")
	}

	if segment.Cite != nil && !w.supports(*segment.Cite) {
		return broken("lead has a cite that does not fit its passage")
	}

	w.answer.Lead = append(w.answer.Lead, *segment)

	return w.send("lead", segment)
}

func (w *answerWork) claim(claim *model.Claim) error {
	slug, ranked := w.slugs[claim.PlaceID]

	switch {
	case !w.writing() || claim.Text == "" || !ranked || !w.asked(claim.NeedID):
		return broken("claim is out of order, empty, or about nothing in the answer")
	case claim.Kind != model.ClaimKindSupport && claim.Kind != model.ClaimKindCaution:
		return broken("claim has a wrong kind")
	case !w.supports(claim.Cite):
		return broken("claim has a cite that does not fit its passage")
	}

	claim.PlaceID = slug
	w.answer.Claims = append(w.answer.Claims, *claim)

	return w.send("claim", claim)
}

func (w *answerWork) asked(needID string) bool {
	for _, need := range w.answer.Needs {
		if need.ID == needID {
			return true
		}
	}

	return false
}

func (w *answerWork) supports(cite model.Cite) bool {
	passage, ok := w.answer.Passages[cite.PassageID]

	return ok && citeFits(cite, passage.Text)
}

func validFallback(change *model.AnswerModeChange) bool {
	return change.Mode == model.AnswerModeSearchOnly &&
		(change.Reason == model.LimitReasonModelUnavailable ||
			change.Reason == model.LimitReasonDaily && change.ResetsAt != nil)
}

// stopWriting drops what was written and says that only search results are left.
func (w *answerWork) stopWriting(change model.AnswerModeChange) error {
	change.Mode = model.AnswerModeSearchOnly
	if change.Reason == model.LimitReasonModelUnavailable {
		change.ResetsAt = nil
	}

	w.answer.Mode = change.Mode
	w.answer.Reason = &change.Reason
	w.answer.ResetsAt = change.ResetsAt
	w.answer.Lead = []model.LeadSegment{}
	w.answer.Claims = []model.Claim{}

	return w.send("mode", change)
}

func (w *answerWork) done(ctx context.Context, done *aiservice.AnswerDone) error {
	switch {
	case done.Outcome == model.AnswerOutcomeAnswered && w.placesSent:
		if w.answer.Mode == model.AnswerModeWritten && len(w.answer.Lead)+len(w.answer.Claims) == 0 {
			return broken("a written answer has no text")
		}
	case done.Outcome == model.AnswerOutcomeNoInformation && !w.placesSent:
		if w.candidates != nil {
			// The visitor has seen them, so a reload shows them too.
			w.answer.AnswerPlaces = *w.candidates
		}
	case done.Outcome == model.AnswerOutcomeNoInformation && w.writing() && len(w.answer.Lead)+len(w.answer.Claims) == 0:
		// Too little of what the model wrote held. The places stay: search found them.
	default:
		return broken("done does not fit the events before it")
	}

	w.versions = model.AnswerVersions(done.Versions)

	partial := slices.Contains(done.LeftOut, "words") || slices.Contains(done.LeftOut, "vectors")
	w.complete = w.complete && !partial
	reason := declineReason(ctx, done)

	return w.finish(ctx, model.AnswerDone{
		Outcome:           done.Outcome,
		NotChecked:        done.NotChecked,
		DeclineReason:     reason,
		SuggestedQuestion: w.suggestion(reason, done.SuggestedQuestion),
		Partial:           partial,
	})
}

// suggestion passes on only what the visitor could ask as it is.
func (w *answerWork) suggestion(reason *model.DeclineReason, suggested *string) *string {
	if reason == nil || *reason != model.DeclineReasonUnknownPlace || suggested == nil {
		return nil
	}

	question, err := CleanQuestion(*suggested)
	if err != nil || question == w.answer.Question {
		return nil
	}

	return &question
}

// declineReason drops a reason that this version does not know. The sentence beside it still says why.
func declineReason(ctx context.Context, done *aiservice.AnswerDone) *model.DeclineReason {
	if done.Outcome != model.AnswerOutcomeNoInformation || done.DeclineReason == nil {
		return nil
	}

	switch *done.DeclineReason {
	case model.DeclineReasonLiveInformation, model.DeclineReasonPersonalAdvice, model.DeclineReasonNotTravel,
		model.DeclineReasonImpossible, model.DeclineReasonTooVague, model.DeclineReasonUnknownPlace, model.DeclineReasonLimitsNotMet,
		model.DeclineReasonNotInGuide, model.DeclineReasonNotSupported:
		return done.DeclineReason
	default:
		slog.WarnContext(ctx, "ai service declined for a reason that is not in the contract")

		return nil
	}
}

// unsupported reports places without an answer. The next try may find better words, so it is not cached.
func (w *answerWork) unsupported() bool {
	return w.placesSent && w.answer.Outcome == model.AnswerOutcomeNoInformation
}

// finish stores the answer and then sends the last event, so that a visitor who
// saves the trip at once finds it.
func (w *answerWork) finish(ctx context.Context, done model.AnswerDone) error {
	w.answer.AnswerDone = done
	w.service.store(ctx, w)

	return w.send("done", done)
}

func (w *answerWork) send(event string, data any) error {
	if err := w.sink.Send(event, data); err != nil {
		return clientGone(err)
	}

	return nil
}

func validNeeds(needs []model.Need) bool {
	seen := map[string]bool{}

	for _, need := range needs {
		switch need.Kind {
		case model.NeedKindWeather, model.NeedKindGuide, model.NeedKindSafety:
		default:
			return false
		}

		if need.ID == "" || need.Label == "" || seen[need.ID] {
			return false
		}

		seen[need.ID] = true
	}

	return len(needs) <= maxNeeds
}

// checkedPhrases returns the phrases only when they are the question, cut into
// pieces. Otherwise the question is one piece without links.
func checkedPhrases(question string, start *aiservice.AnswerStart) []model.Phrase {
	if len(start.Phrases) == 0 {
		return []model.Phrase{}
	}

	needs := map[string]bool{}
	for _, need := range start.Needs {
		needs[need.ID] = true
	}

	var joined strings.Builder

	for index, phrase := range start.Phrases {
		joined.WriteString(phrase.Text)

		if phrase.NeedID != nil && !needs[*phrase.NeedID] {
			start.Phrases[index].NeedID = nil
		}
	}

	if joined.String() != question {
		return []model.Phrase{{Text: question}}
	}

	return start.Phrases
}
