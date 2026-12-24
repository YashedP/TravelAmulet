package model

import (
	"encoding/json"

	"github.com/YashedP/TravelAmulet/internal/timestamp"
)

// AnswerMode says whether the model wrote the answer.
type AnswerMode string

const (
	AnswerModeWritten    AnswerMode = "written"
	AnswerModeSearchOnly AnswerMode = "search_only"
)

// LimitReason says why an answer is search results only.
type LimitReason string

const (
	LimitReasonModelUnavailable LimitReason = "model_unavailable"
	// LimitReasonVisitor is this visitor's own daily number of written answers.
	LimitReasonVisitor LimitReason = "visitor_limit"
	// LimitReasonDaily is everybody's daily number or budget.
	LimitReasonDaily LimitReason = "daily_limit"
)

// AnswerOutcome is how an answer ended.
type AnswerOutcome string

const (
	AnswerOutcomeAnswered      AnswerOutcome = "answered"
	AnswerOutcomeNoInformation AnswerOutcome = "no_information"
)

// DeclineReason says why there is no good information.
type DeclineReason string

const (
	// DeclineReasonLiveInformation needs prices, free places, or queues of today.
	DeclineReasonLiveInformation DeclineReason = "live_information"
	// DeclineReasonPersonalAdvice depends on one person's medical or legal situation.
	DeclineReasonPersonalAdvice DeclineReason = "personal_advice"
	DeclineReasonNotTravel      DeclineReason = "not_travel"
	// DeclineReasonImpossible is a question that contradicts itself.
	DeclineReasonImpossible DeclineReason = "impossible"
	// DeclineReasonTooVague is a question that every place fits, such as "somewhere nice".
	DeclineReasonTooVague     DeclineReason = "too_vague"
	DeclineReasonUnknownPlace DeclineReason = "unknown_place"
	DeclineReasonLimitsNotMet DeclineReason = "limits_not_met"
	DeclineReasonNotInGuide   DeclineReason = "not_in_guide"
	// DeclineReasonNotSupported comes after places: too little that was written about them held.
	DeclineReasonNotSupported DeclineReason = "not_supported"
)

// NeedKind says what fills a need's column.
type NeedKind string

const (
	NeedKindWeather NeedKind = "weather"
	NeedKindGuide   NeedKind = "guide"
	NeedKindSafety  NeedKind = "safety"
)

// ClaimKind says whether a claim speaks for a place or warns about it.
type ClaimKind string

const (
	ClaimKindSupport ClaimKind = "support"
	ClaimKindCaution ClaimKind = "caution"
)

// Cite marks the words that support a claim. Start and End count Unicode code
// points in the passage's text, and End is exclusive.
type Cite struct {
	PassageID string `json:"passage_id"`
	Start     int    `json:"start"`
	End       int    `json:"end"`
	Quote     string `json:"quote"`
}

// Match is a passage that made search pick a place. The offsets and the quote
// are left out together when search knows the passage and not the words.
type Match struct {
	PassageID string  `json:"passage_id"`
	Start     *int    `json:"start,omitempty"`
	End       *int    `json:"end,omitempty"`
	Quote     *string `json:"quote,omitempty"`
}

// Phrase is a piece of the question. All pieces joined are the question.
type Phrase struct {
	Text   string  `json:"text"`
	NeedID *string `json:"need_id"`
}

// Need is something the visitor asked for, and a column of the answer's table.
type Need struct {
	ID    string   `json:"id"`
	Label string   `json:"label"`
	Kind  NeedKind `json:"kind"`
}

// AnswerHead is the first event of an answer.
type AnswerHead struct {
	ID        string          `json:"id"`
	Question  string          `json:"question"`
	Mode      AnswerMode      `json:"mode"`
	Reason    *LimitReason    `json:"reason"`
	ResetsAt  *timestamp.Time `json:"resets_at"`
	Month     *int            `json:"month"`
	Phrases   []Phrase        `json:"phrases"`
	Needs     []Need          `json:"needs"`
	CreatedAt timestamp.Time  `json:"created_at"`
}

// AnswerStart is AnswerHead as the stream sends it.
type AnswerStart struct {
	AnswerHead

	// Cached is true when an earlier visitor's answer to the same question is sent again.
	Cached bool `json:"cached"`
	// ExpiresAt is until when the answer can be read again by its id.
	ExpiresAt timestamp.Time `json:"expires_at"`
}

type RankedPlace struct {
	Rank    int     `json:"rank"`
	Place   Place   `json:"place"`
	Matches []Match `json:"matches"`
}

// AnswerPlaces is the event with the places and every passage later events cite.
type AnswerPlaces struct {
	Places   []RankedPlace      `json:"places"`
	Passages map[string]Passage `json:"passages"`
}

// LeadSegment is a piece of the opening paragraph. A segment with a fact has a cite.
type LeadSegment struct {
	Index int    `json:"index"`
	Text  string `json:"text"`
	Cite  *Cite  `json:"cite"`
}

// Claim is one finding about one place and one need.
type Claim struct {
	PlaceID string    `json:"place_id"`
	NeedID  string    `json:"need_id"`
	Kind    ClaimKind `json:"kind"`
	Text    string    `json:"text"`
	Cite    Cite      `json:"cite"`
}

// AnswerModeChange is sent when the model fails after the places were sent.
type AnswerModeChange struct {
	Mode     AnswerMode      `json:"mode"`
	Reason   LimitReason     `json:"reason"`
	ResetsAt *timestamp.Time `json:"resets_at"`
}

// AnswerDone is the last event of an answer.
type AnswerDone struct {
	Outcome AnswerOutcome `json:"outcome"`
	// NotChecked is a sentence for the visitor: what the sources could not decide,
	// or, with no_information, why there is no answer.
	NotChecked *string `json:"not_checked"`
	// DeclineReason is null when there is an answer, and when nobody said why there is none.
	// Answers stored before 24 December 2026 do not have it.
	DeclineReason *DeclineReason `json:"decline_reason"`
	// SuggestedQuestion is the question with its one misspelled place name put right.
	// Only with unknown_place, and null when it is not clear which place was meant.
	SuggestedQuestion *string `json:"suggested_question"`
	// Partial is true when a part of the search was too slow or failed and was left out. The
	// places were found, and asking again may find better ones. Answers stored before 25 December
	// 2026 do not have it.
	Partial bool `json:"partial"`
}

// AnswerFailure is the last event of a stream that ended with an error.
type AnswerFailure struct {
	// Code is search_timeout, search_unavailable, or internal_error.
	Code   string `json:"code"`
	Title  string `json:"title"`
	Status int    `json:"status"`
	// Counted is false when the visitor got the question back, so asking again costs nothing.
	Counted bool `json:"counted"`
}

// Answer is a whole answer in one piece.
type Answer struct {
	AnswerHead
	AnswerPlaces
	AnswerDone

	Lead   []LeadSegment `json:"lead"`
	Claims []Claim       `json:"claims"`
}

// KeptAnswer is an answer read again. When it expires is not a part of the
// answer: a saved trip holds the same answer and keeps it.
type KeptAnswer struct {
	Answer

	// ExpiresAt is until when the answer can be read by its id.
	ExpiresAt timestamp.Time `json:"expires_at"`
}

// ExampleAnswer is the answer that the home page shows.
type ExampleAnswer struct {
	KeptAnswer

	// GeneratedAt is when the answer was made, which is also its created_at.
	GeneratedAt timestamp.Time `json:"generated_at"`
}

// AnswerVersions names what produced an answer.
type AnswerVersions struct {
	Prompt *string `db:"prompt_version"`
	Model  *string `db:"model"`
	Index  *int64  `db:"index_version"`
}

// TripPlace is a place in the list of trips.
type TripPlace struct {
	ID   string `json:"id"`
	Name string `json:"name"`
	// HighC is the daytime high of the month asked about, or null.
	HighC *float64 `json:"high_c"`
}

// TripSummary is a saved trip in a list.
type TripSummary struct {
	ID       string         `json:"id"`
	SavedAt  timestamp.Time `json:"saved_at"`
	AnswerID string         `json:"answer_id"`
	// Name is the visitor's own name for the trip, or null.
	Name     *string     `json:"name"`
	Question string      `json:"question"`
	Month    *int        `json:"month"`
	Places   []TripPlace `json:"places"`
}

type TripListResponse struct {
	Items      []TripSummary `json:"items"`
	NextCursor *string       `json:"next_cursor"`
}

// Trip is a saved trip with its answer, exactly as it was shown.
type Trip struct {
	ID      string         `json:"id"`
	SavedAt timestamp.Time `json:"saved_at"`
	Name    *string        `json:"name"`
	// Answer has the form of model.Answer.
	Answer json.RawMessage `json:"answer" swaggertype:"object"`
}
