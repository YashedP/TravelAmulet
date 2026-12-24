package service

import (
	"context"
	"crypto/hmac"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"net/netip"
	"time"

	"github.com/google/uuid"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/trace"

	"github.com/YashedP/TravelAmulet/internal/aiservice"
	"github.com/YashedP/TravelAmulet/internal/model"
	"github.com/YashedP/TravelAmulet/internal/repository"
	"github.com/YashedP/TravelAmulet/internal/telemetry"
	"github.com/YashedP/TravelAmulet/internal/timestamp"
)

var (
	// ErrSearchUnavailable reports that not even search results could be found.
	ErrSearchUnavailable = errors.New("search unavailable")
	// ErrSearchTimeout is the same, because the search took too long. The same
	// question often works a moment later.
	ErrSearchTimeout = errors.New("search took too long")
)

const (
	storeTimeout = 5 * time.Second
	// ipv6VisitorBits: one household gets a whole /64, so all of it is one visitor.
	ipv6VisitorBits = 64
)

// RateLimitedError reports a visitor who asked too much in a short time.
type RateLimitedError struct {
	RetryAfter time.Duration
}

func (e *RateLimitedError) Error() string {
	return "too many questions"
}

// UnansweredError reports a question that ended without places, by our fault.
type UnansweredError struct {
	Cause error
	// Counted is false when the visitor got the question back.
	Counted bool
}

func (e *UnansweredError) Error() string {
	return e.Cause.Error()
}

func (e *UnansweredError) Unwrap() error {
	return e.Cause
}

// AnswerSettings are the limits on asking and how long answers are kept.
type AnswerSettings struct {
	RateLimit    int
	RateWindow   time.Duration
	DailyWritten int
	Timeout      time.Duration
	CacheTTL     time.Duration
	Retention    time.Duration
	// TraceQuestions puts the question on its span. For developers only.
	TraceQuestions bool
}

type answerAIClient interface {
	Answer(ctx context.Context, question aiservice.AnswerRequest) (*aiservice.AnswerStream, error)
	AnswerVersion(ctx context.Context) (aiservice.AnswerVersions, error)
	Search(ctx context.Context, question string, places, passagesPerPlace int) (aiservice.AnswerPlaces, *int64, error)
}

type answerPlaces interface {
	Hydrate(ctx context.Context, found *aiservice.AnswerPlaces) (*HydratedPlaces, error)
}

// AnswerSink receives the events of an answer. An error means that nobody reads any more.
type AnswerSink interface {
	Send(event string, data any) error
}

var (
	_ answerAIClient = (*aiservice.Client)(nil)
	_ answerPlaces   = (*PlaceService)(nil)
)

// AnswerService answers questions: from the cache, from the AI service, or with
// search results when the model cannot write.
type AnswerService struct {
	ai         answerAIClient
	places     answerPlaces
	answers    repository.AnswerRepository
	limits     repository.AskLimitRepository
	settings   AnswerSettings
	visitorKey []byte
	version    *currentVersion
	metrics    answerMetrics
}

// NewAnswerService returns the service. secret keys the hash of visitors' addresses.
func NewAnswerService(
	ai answerAIClient,
	places answerPlaces,
	answers repository.AnswerRepository,
	limits repository.AskLimitRepository,
	secret []byte,
	settings AnswerSettings,
) *AnswerService {
	return &AnswerService{
		ai:         ai,
		places:     places,
		answers:    answers,
		limits:     limits,
		settings:   settings,
		visitorKey: keyedHash(secret, "ask limits v1"),
		version:    &currentVersion{ai: ai},
		metrics:    newAnswerMetrics(),
	}
}

// Ask answers a question that CleanQuestion returned and sends the events of
// the answer to sink. An error means that the stream has no last event yet.
func (s *AnswerService) Ask(ctx context.Context, question, visitorIP string, sink AnswerSink) error {
	started := time.Now()

	ctx, span := telemetry.Tracer().Start(ctx, "answer question")
	defer span.End()

	if s.settings.TraceQuestions {
		span.SetAttributes(attribute.String("travelamulet.question", question))
	}

	visitor := s.visitor(visitorIP)

	wait, err := s.limits.Take(ctx, visitor, s.settings.RateLimit, s.settings.RateWindow)
	if err != nil {
		err = fmt.Errorf("check question limit: %w", err)
		if ctx.Err() != nil {
			err = clientGone(err)
		}

		// A question that fails here fails for the visitor too, so it is counted like the others.
		s.finished(ctx, span, answerResult{answer: &model.Answer{}, cache: cacheMiss}, err, started)

		return err
	}

	if wait > 0 {
		s.metrics.limited(ctx, "rate")

		return &RateLimitedError{RetryAfter: wait}
	}

	key := questionKey(question)
	result := answerResult{cache: cacheMiss}

	if cached := s.cached(ctx, key); cached != nil {
		err = replay(cached, sink)
		result = answerResult{answer: &cached.Answer, cache: cacheHit}
	} else {
		result.answer, err = s.write(ctx, question, key, visitor, sink)
	}

	s.finished(ctx, span, result, err, started)

	if errors.Is(err, ErrSearchUnavailable) || errors.Is(err, ErrSearchTimeout) {
		return &UnansweredError{Cause: err, Counted: !s.giveQuestionBack(ctx, visitor)}
	}

	return err
}

func (s *AnswerService) finished(ctx context.Context, span trace.Span, result answerResult, err error, started time.Time) {
	result.describe(span, err)
	s.metrics.finished(ctx, result, err, time.Since(started))
}

// Stored returns a finished answer by its id, or repository.ErrAnswerNotFound.
func (s *AnswerService) Stored(ctx context.Context, id string) (*repository.StoredAnswer, error) {
	stored, err := s.answers.ByID(ctx, id, timestamp.Now())
	if err != nil {
		return nil, fmt.Errorf("find answer: %w", err)
	}

	return stored, nil
}

// Kept is Stored, decoded, with the time when it expires.
func (s *AnswerService) Kept(ctx context.Context, id string) (*model.KeptAnswer, error) {
	stored, err := s.Stored(ctx, id)
	if err != nil {
		return nil, err
	}

	return keptAnswer(stored)
}

func keptAnswer(stored *repository.StoredAnswer) (*model.KeptAnswer, error) {
	answer, err := decodeAnswer(stored)
	if err != nil {
		return nil, err
	}

	return &model.KeptAnswer{Answer: *answer, ExpiresAt: stored.ExpiresAt}, nil
}

// Answer is Stored, decoded.
func (s *AnswerService) Answer(ctx context.Context, id string) (*model.Answer, error) {
	stored, err := s.Stored(ctx, id)
	if err != nil {
		return nil, err
	}

	return decodeAnswer(stored)
}

func decodeAnswer(stored *repository.StoredAnswer) (*model.Answer, error) {
	var answer model.Answer
	if err := json.Unmarshal(stored.Body, &answer); err != nil {
		return nil, fmt.Errorf("decode stored answer: %w", err)
	}

	return &answer, nil
}

// cached returns an answer to the same question from the last day that today's
// prompt, model, and index would write again. A failure is a miss.
func (s *AnswerService) cached(ctx context.Context, key []byte) *model.KeptAnswer {
	version, known := s.version.get(ctx)
	if !known {
		return nil
	}

	now := timestamp.Now()

	stored, err := s.answers.Cached(ctx, repository.CacheQuery{
		QuestionKey: key,
		Prompt:      *version.Prompt,
		Model:       *version.Model,
		CreatedFrom: now.Add(-s.settings.CacheTTL),
		Now:         now,
	})
	if errors.Is(err, repository.ErrAnswerNotFound) {
		return nil
	}

	if err == nil {
		var answer *model.KeptAnswer

		answer, err = keptAnswer(stored)
		if err == nil {
			return answer
		}
	}

	slog.WarnContext(ctx, "answer cache not read", "error", err)

	return nil
}

// replay sends a finished answer as the events it was made of.
func replay(answer *model.KeptAnswer, sink AnswerSink) error {
	start := model.AnswerStart{AnswerHead: answer.AnswerHead, Cached: true, ExpiresAt: answer.ExpiresAt}
	if err := sink.Send("answer", start); err != nil {
		return clientGone(err)
	}

	if len(answer.Places) > 0 {
		if err := sink.Send("places", answer.AnswerPlaces); err != nil {
			return clientGone(err)
		}
	}

	for _, segment := range answer.Lead {
		if err := sink.Send("lead", segment); err != nil {
			return clientGone(err)
		}
	}

	for _, claim := range answer.Claims {
		if err := sink.Send("claim", claim); err != nil {
			return clientGone(err)
		}
	}

	if err := sink.Send("done", answer.AnswerDone); err != nil {
		return clientGone(err)
	}

	return nil
}

// write lets the AI service answer, within the visitor's daily number. The
// number counts written answers only.
func (s *AnswerService) write(ctx context.Context, question string, key, visitor []byte, sink AnswerSink) (*model.Answer, error) {
	today := time.Now().UTC()

	mayWrite, err := s.limits.TakeWritten(ctx, visitor, today, s.settings.DailyWritten)
	if err != nil {
		return nil, fmt.Errorf("check daily limit: %w", err)
	}

	if !mayWrite {
		s.metrics.limited(ctx, "visitor_daily")
	}

	work := s.newWork(question, key, mayWrite, today, sink)
	err = work.run(ctx)

	// A visitor who leaves while the model writes still used it.
	used := work.answer.Mode == model.AnswerModeWritten && (err == nil || errors.Is(err, errClientGone))
	if mayWrite && !used {
		s.giveBack(ctx, visitor, today)
	}

	return &work.answer, err
}

func (s *AnswerService) newWork(question string, key []byte, mayWrite bool, now time.Time, sink AnswerSink) *answerWork {
	return &answerWork{
		service:  s,
		sink:     sink,
		mayWrite: mayWrite,
		complete: true,
		answer: model.Answer{
			AnswerHead: model.AnswerHead{
				ID:        uuid.NewString(),
				Question:  question,
				Phrases:   []model.Phrase{},
				Needs:     []model.Need{},
				CreatedAt: timestamp.From(now),
			},
			AnswerPlaces: model.AnswerPlaces{Places: []model.RankedPlace{}, Passages: map[string]model.Passage{}},
			Lead:         []model.LeadSegment{},
			Claims:       []model.Claim{},
		},
		key: key,
	}
}

// giveQuestionBack reports whether the visitor may ask once more for it.
func (s *AnswerService) giveQuestionBack(ctx context.Context, visitor []byte) bool {
	ctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), storeTimeout)
	defer cancel()

	returned, err := s.limits.Return(ctx, visitor, s.settings.RateLimit, s.settings.RateWindow)
	if err != nil {
		slog.WarnContext(ctx, "question not given back", "error", err)
	}

	return returned
}

func (s *AnswerService) giveBack(ctx context.Context, visitor []byte, day time.Time) {
	ctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), storeTimeout)
	defer cancel()

	if err := s.limits.ReturnWritten(ctx, visitor, day); err != nil {
		slog.WarnContext(ctx, "written answer not given back", "error", err)
	}
}

// store keeps a finished answer. A failure costs a reload or a saved trip, not the answer.
func (s *AnswerService) store(ctx context.Context, work *answerWork) {
	ctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), storeTimeout)
	defer cancel()

	body, err := json.Marshal(work.answer)
	if err == nil {
		versions := work.versions
		err = s.answers.Save(ctx, &repository.StoredAnswer{
			AnswerVersions: versions,
			ID:             work.answer.ID,
			QuestionKey:    work.key,
			Cacheable: work.answer.Mode == model.AnswerModeWritten && work.complete && !work.answer.Partial && !work.unsupported() &&
				versions.Prompt != nil && versions.Model != nil && versions.Index != nil,
			Body:      body,
			CreatedAt: work.answer.CreatedAt,
			ExpiresAt: s.expiry(&work.answer),
		})
	}

	if err != nil {
		slog.ErrorContext(ctx, "answer not stored", "error", err)
	}
}

func (s *AnswerService) expiry(answer *model.Answer) timestamp.Time {
	return answer.CreatedAt.Add(s.settings.Retention)
}

// visitor turns an address into the key of its counters. The hash is keyed, so
// the table does not give the addresses away.
func (s *AnswerService) visitor(ip string) []byte {
	if address, err := netip.ParseAddr(ip); err == nil {
		address = address.Unmap().WithZone("")
		if address.Is6() {
			if prefix, err := address.Prefix(ipv6VisitorBits); err == nil {
				ip = prefix.String()
			}
		} else {
			ip = address.String()
		}
	}

	return keyedHash(s.visitorKey, ip)
}

func keyedHash(key []byte, value string) []byte {
	mac := hmac.New(sha256.New, key)
	_, _ = mac.Write([]byte(value))

	return mac.Sum(nil)
}

func nextMidnight(now time.Time) *timestamp.Time {
	year, month, day := now.UTC().Date()

	return timestamp.Ptr(time.Date(year, month, day+1, 0, 0, 0, 0, time.UTC))
}

func (r *answerResult) describe(span trace.Span, err error) {
	span.SetAttributes(
		attribute.String("travelamulet.answer.outcome", r.outcome(err)),
		attribute.String("travelamulet.answer.mode", r.mode()),
		attribute.String("travelamulet.answer.reason", r.reason()),
		attribute.String("travelamulet.answer.cache", r.cache),
		attribute.String("travelamulet.answer.failure", failure(err)),
		attribute.Bool("travelamulet.answer.partial", r.answer.Partial),
		attribute.Int("travelamulet.answer.places", len(r.answer.Places)),
		attribute.Int("travelamulet.answer.claims", len(r.answer.Claims)),
	)

	if r.answer.ID != "" {
		span.SetAttributes(attribute.String("travelamulet.answer.id", r.answer.ID))
	}
}
