//nolint:forcetypeassert,goconst,paralleltest,tparallel // Events are checked as the JSON they are, and subtests share one visitor.
package app_test

import (
	"context"
	"io"
	"net/http"
	"strings"
	"testing"
	"time"

	"github.com/YashedP/TravelAmulet/internal/config"
)

func TestAskStreamsAWrittenAnswer(t *testing.T) {
	t.Parallel()

	ai := newFakeAI(t)
	api, _ := startSeeded(t, ai, nil)
	v := newVisitor(t, api, "203.0.113.1")
	got := v.ask(api, "  Warm food\nin February ")

	if names(got) != "answer places lead claim done" {
		t.Fatalf("events = %s", names(got))
	}

	head := got[0].data
	if head["question"] != "Warm food in February" || head["mode"] != "written" || head["month"] != 2.0 || head["cached"] != false {
		t.Errorf("answer = %v", head)
	}

	for _, field := range []string{"reason", "resets_at"} {
		if value, ok := head[field]; !ok || value != nil {
			t.Errorf("%s = %v, want null", field, value)
		}
	}

	// The unknown place is gone, the internal id is a page address, and the date is in UTC.
	ranked := got[1].data["places"].([]any)
	if len(ranked) != 1 {
		t.Fatalf("places = %v", ranked)
	}

	place := ranked[0].(map[string]any)["place"].(map[string]any)
	if place["id"] != "lisbon" || place["kind"] != "town" || place["region"] != "Lisbon Region" || place["country"] != "Portugal" {
		t.Errorf("place = %v", place)
	}

	if issued := place["advisory"].(map[string]any)["issued_at"]; issued != "2026-07-07T00:00:00Z" {
		t.Errorf("issued_at = %v", issued)
	}

	// A match whose words are wrong keeps only its passage.
	matches := ranked[0].(map[string]any)["matches"].([]any)
	if matches[0].(map[string]any)["quote"] != lisbonQuote || len(matches[1].(map[string]any)) != 1 {
		t.Errorf("matches = %v", matches)
	}

	passage := got[1].data["passages"].(map[string]any)[passage2].(map[string]any)
	if passage["text"] != lisbonText || passage["url"] != "https://en.wikivoyage.org/wiki/Lisbon#Eat" || passage["revision_id"] != 20798.0 {
		t.Errorf("passage = %v", passage)
	}

	if got[3].data["place_id"] != "lisbon" {
		t.Errorf("claim = %v", got[3].data)
	}

	var whole map[string]any

	v.json(api, http.MethodGet, "/v1/answers/"+head["id"].(string), "", http.StatusOK, &whole)

	if whole["outcome"] != "answered" || len(whole["claims"].([]any)) != 1 || len(whole["lead"].([]any)) != 1 || whole["not_checked"] == nil {
		t.Errorf("stored answer = %v", whole)
	}
}

// Every way the internal contract lets an answer end, and every way it can break.
func TestAskOutcomes(t *testing.T) {
	t.Parallel()

	places := sse("places", oneLine(placesJSON()))
	written := sse("start", startWritten) + places + sse("lead", lead0)
	badClaim := strings.Replace(claimJSON(), `"start":`, `"start":1`, 1)
	fallback := "answer places lead mode done"
	chosen := sse("start", startWritten) + sse("candidates", oneLine(threePlaces))
	kept := "answer candidates places mode done"

	tests := []struct {
		name   string
		script http.HandlerFunc
		events string
		// reason is that of the last mode the visitor was told, or the code of a failure.
		reason string
	}{
		{"no model", events(sse("start", startNoModel), places, sse("done", doneSearch)), "answer places done", "model_unavailable"},
		{"daily budget used up", events(sse("start", startDaily), places, sse("done", doneSearch)), "answer places done", "daily_limit"},
		{"nothing found", events(sse("start", startWritten), sse("done", doneNothing)), "answer done", ""},
		{"model fails midway", events(written, sse("mode", `{"mode":"search_only","reason":"model_unavailable","resets_at":null}`), sse("done", doneSearch)), fallback, "model_unavailable"},
		{"budget ends midway", events(written, sse("mode", `{"mode":"search_only","reason":"daily_limit","resets_at":"2026-12-24T00:00:00Z"}`), sse("done", doneSearch)), fallback, "daily_limit"},
		{"error after places", events(written, sse("error", `{"code":"internal"}`)), fallback, "model_unavailable"},
		{"stream cut after places", events(written), fallback, "model_unavailable"},
		{"stream cut inside an event", events(written, "event: claim\ndata: {\"place"), fallback, "model_unavailable"},
		{"stream cut after the fallback", events(written, sse("mode", `{"mode":"search_only","reason":"model_unavailable","resets_at":null}`)), fallback, "model_unavailable"},
		{"broken JSON", events(written, sse("claim", `{"place_id":`)), fallback, "model_unavailable"},
		{"unknown event", events(written, sse("surprise", `{}`)), fallback, "model_unavailable"},
		{"quote not in the passage", events(written, sse("claim", badClaim), sse("done", doneAnswered)), fallback, "model_unavailable"},
		{"claim about an unknown need", events(written, sse("claim", strings.Replace(claimJSON(), "food", "surf", 1))), fallback, "model_unavailable"},
		{"too little held", events(sse("start", startWritten), places, sse("done", doneUnsupported)), "answer places done", ""},
		{"no information after a text", events(written, sse("done", doneUnsupported)), fallback, "model_unavailable"},
		{"written without a text", events(sse("start", startWritten), places, sse("done", doneAnswered)), "answer places mode done", "model_unavailable"},
		{"error before places", events(sse("start", startWritten), sse("error", `{"code":"search_unavailable"}`)), "answer error", "search_unavailable"},
		{"search too slow", events(sse("start", startWritten), sse("error", `{"code":"timeout"}`)), "answer error", "search_timeout"},
		{"timeout after places", events(written, sse("error", `{"code":"timeout"}`)), fallback, "model_unavailable"},
		{"stream cut before places", events(sse("start", startWritten)), "answer error", "search_unavailable"},
		{"places without a start", events(places), "", "search_unavailable"},
		{"empty stream", events(), "", "search_unavailable"},
		{"candidates, then a text", events(chosen, places, sse("lead", lead0), sse("done", doneAnswered)), "answer candidates places lead done", ""},
		{"candidates, and none of them fits", events(chosen, sse("done", doneNothing)), "answer candidates done", ""},
		{"candidates, and too little held", events(chosen, places, sse("done", doneUnsupported)), "answer candidates places done", ""},
		{"candidates, and the model fails", events(chosen, places, sse("mode", `{"mode":"search_only","reason":"model_unavailable","resets_at":null}`), sse("done", doneSearch)), kept, "model_unavailable"},
		{"candidates twice", events(chosen, sse("candidates", oneLine(threePlaces))), kept, "model_unavailable"},
		{"candidates after places", events(sse("start", startWritten), places, sse("candidates", oneLine(threePlaces))), "answer places mode done", "model_unavailable"},
		{"candidates that nobody has", events(sse("start", startWritten), sse("candidates", `{"places":[{"place_id":"wv-404","matches":[]}],"passages":[]}`), places, sse("lead", lead0), sse("done", doneAnswered)), "answer places lead done", ""},
		{"candidates without a model", events(sse("start", startNoModel), sse("candidates", oneLine(threePlaces)), places), "answer error", "search_unavailable"},
		{"server error", func(w http.ResponseWriter, _ *http.Request) {
			http.Error(w, "secret detail", http.StatusInternalServerError)
		}, "", "search_unavailable"},
		{"search not ready", func(w http.ResponseWriter, _ *http.Request) { w.WriteHeader(http.StatusServiceUnavailable) }, "", "search_unavailable"},
		{"database too slow", func(w http.ResponseWriter, _ *http.Request) { w.WriteHeader(http.StatusGatewayTimeout) }, "", "search_timeout"},
	}

	ai := newFakeAI(t)
	api, _ := startSeeded(t, ai, nil)
	v := newVisitor(t, api, "203.0.113.2")

	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			ai.script(test.name, test.script)

			if test.events == "" {
				v.problem(api, http.MethodPost, "/v1/answers", question(test.name), http.StatusServiceUnavailable, test.reason)

				return
			}

			got := v.ask(api, test.name)
			if names(got) != test.events {
				t.Fatalf("events = %s, want %s", names(got), test.events)
			}

			if reason := lastReason(got); reason != test.reason {
				t.Errorf("reason = %q, want %q", reason, test.reason)
			}

			last := got[len(got)-1]
			path := "/v1/answers/" + got[0].data["id"].(string)

			if last.name == "error" {
				if last.data["status"] != 503.0 {
					t.Errorf("error = %v", last.data)
				}

				v.problem(api, http.MethodGet, path, "", http.StatusNotFound, "answer_not_found")

				return
			}

			// What can be read again is what the visitor was left with.
			var whole map[string]any

			v.json(api, http.MethodGet, path, "", http.StatusOK, &whole)

			if test.reason != "" && (whole["mode"] != "search_only" || len(whole["lead"].([]any))+len(whole["claims"].([]any)) != 0) {
				t.Errorf("stored answer keeps what was dropped: %v", whole)
			}
		})
	}
}

// The last event says why there is no answer, and what was not checked, with and without a model.
func TestAskSaysWhy(t *testing.T) {
	t.Parallel()

	places := sse("places", oneLine(placesJSON()))
	unknown := strings.Replace(doneNothing, "unknown_place", "a new reason", 1)
	vague := strings.Replace(doneNothing, "unknown_place", "too_vague", 1)
	tests := []struct {
		question, start, places, done string
		outcome, sentence             string
		reason                        any
	}{
		{"declined", startWritten, "", doneNothing, "no_information", "Nobody knows it.", "unknown_place"},
		{"declined without a model", startNoModel, "", doneNothing, "no_information", "Nobody knows it.", "unknown_place"},
		{"a reason of a later version", startNoModel, "", unknown, "no_information", "Nobody knows it.", nil},
		{"somewhere nice", startNoModel, "", vague, "no_information", "Nobody knows it.", "too_vague"},
		{"too little held", startWritten, places, doneUnsupported, "no_information", "Not clearly answered.", "not_supported"},
		{"search only", startNoModel, places, doneSearch, "answered", "Prices are not checked.", nil},
	}

	ai := newFakeAI(t)
	api, _ := startSeeded(t, ai, nil)
	v := newVisitor(t, api, "203.0.113.40")

	for _, test := range tests {
		ai.script(test.question, events(sse("start", test.start), test.places, sse("done", test.done)))

		got := v.ask(api, test.question)

		var whole map[string]any

		v.json(api, http.MethodGet, "/v1/answers/"+got[0].data["id"].(string), "", http.StatusOK, &whole)

		for from, done := range map[string]map[string]any{"stream": got[len(got)-1].data, "stored": whole} {
			if done["outcome"] != test.outcome || done["not_checked"] != test.sentence || done["decline_reason"] != test.reason {
				t.Errorf("%s, %s: %v, %v, %v", test.question, from, done["outcome"], done["not_checked"], done["decline_reason"])
			}
		}

		if found := len(whole["places"].([]any)); (found > 0) != (test.places != "") {
			t.Errorf("%s: %d places are kept", test.question, found)
		}
	}
}

func TestCandidatesStayWhenNothingWasChosen(t *testing.T) {
	t.Parallel()

	ai := newFakeAI(t)
	api, _ := startSeeded(t, ai, nil)
	v := newVisitor(t, api, "203.0.113.42")
	found := sse("start", startWritten) + sse("candidates", oneLine(threePlaces))
	ids := func(from map[string]any) string {
		places := from["places"].([]any)
		list := make([]string, 0, len(places))

		for _, place := range places {
			list = append(list, place.(map[string]any)["place"].(map[string]any)["id"].(string))
		}

		return strings.Join(list, " ")
	}

	for _, test := range []struct{ question, script, outcome, reads string }{
		{"none fits", found + sse("done", doneNothing), "no_information", "lisbon tromso portugal"},
		{"the stream breaks", found, "answered", "lisbon tromso portugal"},
		{"one was chosen", found + sse("places", oneLine(placesJSON())) + sse("lead", lead0) + sse("done", doneAnswered), "answered", "lisbon"},
	} {
		ai.script(test.question, events(test.script))

		got := v.ask(api, test.question)
		if ids(got[1].data) != "lisbon tromso portugal" || len(got[1].data["passages"].(map[string]any)) != 3 {
			t.Errorf("%s: candidates = %v", test.question, got[1].data)
		}

		var whole map[string]any

		v.json(api, http.MethodGet, "/v1/answers/"+got[0].data["id"].(string), "", http.StatusOK, &whole)

		if whole["outcome"] != test.outcome || ids(whole) != test.reads {
			t.Errorf("%s: read again: %v with %s", test.question, whole["outcome"], ids(whole))
		}
	}

	// Asked again, the model's "none fits" comes from the cache, with the same places.
	again := v.ask(api, "none fits")
	if again[0].data["cached"] != true || names(again) != "answer places done" || ids(again[1].data) != "lisbon tromso portugal" {
		t.Errorf("cached: %s", names(again))
	}
}

func TestAskWorksWithAnAIServiceOneReleaseBehind(t *testing.T) {
	t.Parallel()

	ai := newFakeAI(t)
	ai.behind = true
	api, _ := startSeeded(t, ai, nil)
	v := newVisitor(t, api, "203.0.113.43")

	if got := names(v.ask(api, "food")); got != "answer places lead claim done" {
		t.Errorf("events = %s", got)
	}

	if again := v.ask(api, "food"); again[0].data["cached"] != true {
		t.Error("the version of the older service was not found")
	}
}

func TestAskSuggestsTheRightSpelling(t *testing.T) {
	t.Parallel()

	suggest := func(reason, question string) string {
		return strings.Replace(doneNothing, `"unknown_place"`, `"`+reason+`","suggested_question":`+question, 1)
	}
	tests := []struct {
		question, done string
		want           any
	}{
		{"Food in Lisabon", suggest("unknown_place", `"Food in Lisbon"`), "Food in Lisbon"},
		{"Food in Atlantis", suggest("unknown_place", `null`), nil},
		{"Food from an older service", doneNothing, nil},
		// What the visitor could not ask, and what belongs to no misspelled name.
		{"Food in Lissabon", suggest("unknown_place", `"Food in\u0007 Lisbon"`), nil},
		{"Food in Lisbonn", suggest("not_in_guide", `"Food in Lisbon"`), nil},
	}

	ai := newFakeAI(t)
	api, _ := startSeeded(t, ai, nil)
	v := newVisitor(t, api, "203.0.113.41")

	for _, test := range tests {
		ai.script(test.question, events(sse("start", startNoModel), sse("done", test.done)))

		got := v.ask(api, test.question)

		var whole map[string]any

		v.json(api, http.MethodGet, "/v1/answers/"+got[0].data["id"].(string), "", http.StatusOK, &whole)

		for from, done := range map[string]map[string]any{"stream": got[len(got)-1].data, "stored": whole} {
			if suggested, there := done["suggested_question"]; !there || suggested != test.want {
				t.Errorf("%s, %s: %v", test.question, from, suggested)
			}
		}
	}
}

func TestAskUsesSearchWhenTheAIServiceCannotWrite(t *testing.T) {
	t.Parallel()

	ai := newFakeAI(t)
	ai.prompt = ""
	api, _ := startSeeded(t, ai, nil)
	v := newVisitor(t, api, "203.0.113.3")

	const asked = "Northern lights in march?"

	ai.script(asked, http.NotFound)

	got := v.ask(api, asked)
	if names(got) != "answer places done" {
		t.Fatalf("events = %s", names(got))
	}

	if head := got[0].data; head["mode"] != "search_only" || head["reason"] != "model_unavailable" || head["month"] != 3.0 {
		t.Errorf("answer = %v", head)
	}

	// The topic article has no page, so only the town is left.
	if ranked := got[1].data["places"].([]any); len(ranked) != 1 {
		t.Errorf("places = %v", ranked)
	}

	ai.mu.Lock()
	ai.search = func(w http.ResponseWriter, _ *http.Request) {
		_, _ = io.WriteString(w, `{"index":{"id":1},"places":[]}`)
	}
	ai.mu.Unlock()

	if got := v.ask(api, asked); names(got) != "answer done" || got[1].data["outcome"] != "no_information" {
		t.Errorf("events without results = %s", names(got))
	}

	ai.mu.Lock()
	ai.search = func(w http.ResponseWriter, _ *http.Request) { w.WriteHeader(http.StatusGatewayTimeout) }
	ai.mu.Unlock()

	if got := v.ask(api, asked); names(got) != "answer error" {
		t.Errorf("events without search = %s", names(got))
	}
}

// Hypothesis: something between the AI service and the browser collects events,
// or the server's limits for ordinary replies cut a slow answer.
func TestAskPassesEventsOnAtOnceAndOutlivesServerTimeouts(t *testing.T) {
	t.Parallel()

	const pause = 500 * time.Millisecond

	ai := newFakeAI(t)
	ai.script("slow", func(w http.ResponseWriter, r *http.Request) {
		for _, part := range writtenAnswer() {
			events(part)(w, r)
			time.Sleep(pause)
		}
	})

	dsn := travelDatabase(t)
	// Half as long as the answer takes.
	api := startLimitedAPI(t, dsn, ai.URL, 3*pause, nil)
	exec(t, api, seed)

	got := newVisitor(t, api, "203.0.113.4").ask(api, "slow")

	if names(got) != "answer places lead claim done" {
		t.Fatalf("events = %s", names(got))
	}

	for index := 1; index < len(got); index++ {
		if gap := got[index].at - got[index-1].at; gap < pause/2 {
			t.Errorf("%s came %v after %s: something buffers", got[index].name, gap, got[index-1].name)
		}
	}
}

func TestAskGivesUpOnASlowAnswer(t *testing.T) {
	t.Parallel()

	stopped := make(chan struct{}, 2)
	hang := func(parts ...string) http.HandlerFunc {
		return func(w http.ResponseWriter, r *http.Request) {
			events(parts...)(w, r)
			<-r.Context().Done()

			stopped <- struct{}{}
		}
	}

	ai := newFakeAI(t)
	ai.script("hangs early", hang(sse("start", startWritten)))
	ai.script("hangs late", hang(writtenAnswer()[1:4]...))

	api, _ := startSeeded(t, ai, func(cfg *config.Config) { cfg.AskTimeout = 3 * time.Second })
	v := newVisitor(t, api, "203.0.113.5")

	if got := v.ask(api, "hangs early"); names(got) != "answer error" || got[1].data["code"] != "search_timeout" {
		t.Errorf("events = %s", names(got))
	}

	if got := v.ask(api, "hangs late"); names(got) != "answer places lead mode done" {
		t.Errorf("events = %s", names(got))
	}

	for range 2 {
		select {
		case <-stopped:
		case <-time.After(5 * time.Second):
			t.Fatal("the request to the AI service was not cancelled")
		}
	}
}

func TestAskStopsTheAIServiceWhenTheVisitorLeaves(t *testing.T) {
	t.Parallel()

	stopped := make(chan struct{})
	ai := newFakeAI(t)
	ai.script("leaves", func(w http.ResponseWriter, r *http.Request) {
		events(writtenAnswer()[1:4]...)(w, r)
		<-r.Context().Done()
		close(stopped)
	})

	api, _ := startSeeded(t, ai, nil)
	v := newVisitor(t, api, "203.0.113.6")

	ctx, leave := context.WithCancel(t.Context())
	defer leave()

	response := v.do(ctx, api, http.MethodPost, "/v1/answers", question("leaves"))
	if _, err := io.ReadFull(response.Body, make([]byte, 200)); err != nil {
		t.Fatalf("read start of stream: %v", err)
	}

	leave()

	_ = response.Body.Close()

	select {
	case <-stopped:
	case <-time.After(5 * time.Second):
		t.Fatal("the request to the AI service was not cancelled")
	}

	if stored := count(t, api, "SELECT COUNT(*) FROM answers"); stored != 0 {
		t.Errorf("stored %d answers of a visitor who left", stored)
	}
}

func TestAskRefusesWhatIsNoQuestion(t *testing.T) {
	t.Parallel()

	ai := newFakeAI(t)
	api, _ := startSeeded(t, ai, nil)
	v := newVisitor(t, api, "203.0.113.7")

	for name, body := range map[string]string{
		"empty":             question(" \n "),
		"missing":           `{}`,
		"only marks":        question("?!"),
		"too long":          question(strings.Repeat("é", 401)),
		"control character": question("warm\x00place"),
		"reversed text":     question("warm \u202e place"),
	} {
		t.Run(name, func(t *testing.T) {
			v.t = t
			v.problem(api, http.MethodPost, "/v1/answers", body, http.StatusUnprocessableEntity, "validation_error")
		})
	}

	v.t = t
	v.problem(api, http.MethodPost, "/v1/answers", `{"question":"x","admin":true}`, http.StatusBadRequest, "bad_request")

	if asked := ai.asked(); asked != 0 {
		t.Errorf("the AI service got %d questions", asked)
	}

	if got := v.ask(api, strings.Repeat("é", 400)); names(got) != "answer places lead claim done" {
		t.Errorf("400 characters: events = %s", names(got))
	}

	v.csrf = "wrong"
	v.problem(api, http.MethodPost, "/v1/answers", question("x"), http.StatusForbidden, "invalid_csrf_token")
}

// Two copies of the API on one database.
func TestTwoCopiesShareLimits(t *testing.T) {
	t.Parallel()

	limits := func(cfg *config.Config) {
		cfg.AskRateLimitRequests = 4
		cfg.AskRateLimitWindow = time.Hour
		cfg.AskVisitorDailyWrites = 2
	}
	ai := newFakeAI(t)
	first, dsn := startSeeded(t, ai, limits)
	second := startAPI(t, dsn, ai.URL, limits)
	v := newVisitor(t, first, "203.0.113.8")
	other := newVisitor(t, second, "203.0.113.8")

	for index, step := range []struct {
		v    *visitor
		api  *instance
		mode string
	}{{v, first, "written"}, {other, second, "written"}, {v, first, "search_only"}} {
		// With write false the AI service sends search results without a reason.
		text := "question " + strings.Repeat("x", index+1)
		if step.mode == "search_only" {
			ai.script(text, events(sse("start", strings.Replace(startNoModel, `"model_unavailable"`, "null", 1)), sse("places", oneLine(placesJSON())), sse("done", doneSearch)))
		}

		got := step.v.ask(step.api, text)
		if got[0].data["mode"] != step.mode {
			t.Fatalf("question %d: answer = %v", index+1, got[0].data)
		}

		if step.mode == "search_only" && (got[0].data["reason"] != "visitor_limit" || got[0].data["resets_at"] == nil) {
			t.Errorf("answer over the daily number = %v", got[0].data)
		}
	}

	if last := ai.requests[len(ai.requests)-1]; !strings.Contains(last, `"write":false`) {
		t.Errorf("request over the daily number = %s", last)
	}

	// The fourth question is a cached one: it counts as a question and is written.
	if got := other.ask(second, "question x"); got[0].data["cached"] != true || got[0].data["mode"] != "written" {
		t.Errorf("cached answer over the daily number = %v", got[0].data)
	}

	header := v.problem(first, http.MethodPost, "/v1/answers", question("fifth"), http.StatusTooManyRequests, "rate_limited")
	other.problem(second, http.MethodPost, "/v1/answers", question("fifth"), http.StatusTooManyRequests, "rate_limited")

	if wait := header.Get("Retry-After"); len(wait) != 3 || wait > "900" {
		t.Errorf("Retry-After = %q, want at most a quarter of an hour", wait)
	}

	if exposed := header.Get("Access-Control-Expose-Headers"); !strings.Contains(exposed, "Retry-After") {
		t.Errorf("exposed headers = %q", exposed)
	}

	// Somebody else is not limited, and a whole IPv6 network is one visitor.
	newVisitor(t, first, "203.0.113.9").ask(first, "question x")

	for index := range 5 {
		neighbour := newVisitor(t, first, "2001:db8:1:2::"+string(rune('1'+index)))
		if index < 4 {
			neighbour.ask(first, "question x")
		} else {
			neighbour.problem(first, http.MethodPost, "/v1/answers", question("question x"), http.StatusTooManyRequests, "rate_limited")
		}
	}

	if stored := count(t, first, "SELECT COUNT(*) FROM ask_rate_limits WHERE position('203.0.113'::bytea IN visitor) > 0"); stored != 0 {
		t.Error("an address is stored in the clear")
	}
}

// The page may show that a part of the search is missing, and only when places can be missing.
func TestAskSaysWhenTheSearchWasPartial(t *testing.T) {
	t.Parallel()

	ai := newFakeAI(t)
	api, _ := startSeeded(t, ai, nil)
	v := newVisitor(t, api, "203.0.113.51")
	places := sse("places", oneLine(placesJSON()))

	for leftOut, want := range map[string]bool{`["words"]`: true, `["rerank","vectors"]`: true, `["rerank"]`: false, `[]`: false, `null`: false} {
		done := strings.Replace(doneSearch, "{", `{"left_out":`+leftOut+`,`, 1)
		ai.script("left out "+leftOut, events(sse("start", startNoModel), places, sse("done", done)))

		got := v.ask(api, "left out "+leftOut)
		if got[2].data["partial"] != want {
			t.Errorf("left out %s: partial = %v, want %v", leftOut, got[2].data["partial"], want)
		}

		var whole map[string]any

		v.json(api, http.MethodGet, "/v1/answers/"+got[0].data["id"].(string), "", http.StatusOK, &whole)

		if whole["partial"] != want {
			t.Errorf("left out %s: stored partial = %v, want %v", leftOut, whole["partial"], want)
		}
	}
}

// lastReason is the last mode's reason or the failure's code that the visitor was told.
func lastReason(events []event) string {
	reason := ""

	for _, event := range events {
		for _, field := range []string{"reason", "code"} {
			if value, ok := event.data[field].(string); ok {
				reason = value
			}
		}
	}

	return reason
}

// Hypotheses: our failure uses up the visitor's question, or failing on purpose lifts the limit.
func TestAQuestionWithoutAnAnswerIsGivenBackOnce(t *testing.T) {
	t.Parallel()

	ai := newFakeAI(t)
	ai.script("slow", events(sse("start", startNoModel), sse("error", `{"code":"timeout"}`)))
	ai.script("nothing", events(sse("start", startNoModel), sse("done", doneNothing)))
	ai.script("down", func(w http.ResponseWriter, _ *http.Request) { w.WriteHeader(http.StatusServiceUnavailable) })

	api, _ := startSeeded(t, ai, func(cfg *config.Config) {
		cfg.AskRateLimitRequests = 2
		cfg.AskRateLimitWindow = 2 * time.Hour
	})

	v := newVisitor(t, api, "203.0.113.52")
	if got := v.ask(api, "slow"); got[1].data["counted"] != false {
		t.Errorf("first failure = %v", got[1].data)
	}

	if got := v.ask(api, "slow"); got[1].data["counted"] != true {
		t.Errorf("second failure = %v", got[1].data)
	}

	// One is used up. Having no answer is an answer, so it counts.
	v.ask(api, "nothing")
	v.problem(api, http.MethodPost, "/v1/answers", question("nothing"), http.StatusTooManyRequests, "rate_limited")

	// The same before the stream starts, with the last question of the allowance.
	other := newVisitor(t, api, "203.0.113.53")
	other.ask(api, "nothing")
	other.problem(api, http.MethodPost, "/v1/answers", question("down"), http.StatusServiceUnavailable, "search_unavailable")
	other.ask(api, "nothing")
	other.problem(api, http.MethodPost, "/v1/answers", question("nothing"), http.StatusTooManyRequests, "rate_limited")
}

func TestLimitHoldsForQuestionsAtOnce(t *testing.T) {
	t.Parallel()

	const allowed = 5

	limits := func(cfg *config.Config) {
		cfg.AskRateLimitRequests = allowed
		cfg.AskRateLimitWindow = time.Hour
	}
	ai := newFakeAI(t)
	first, dsn := startSeeded(t, ai, limits)
	copies := []*instance{first, startAPI(t, dsn, ai.URL, limits)}
	visitors := []*visitor{newVisitor(t, copies[0], "203.0.113.10"), newVisitor(t, copies[1], "203.0.113.10")}
	statuses := make(chan int)

	for index := range 20 {
		go func() {
			response, err := visitors[index%2].try(t.Context(), copies[index%2], http.MethodPost, "/v1/answers", question("at once"))
			if err != nil {
				t.Errorf("ask: %v", err)

				statuses <- 0

				return
			}

			_, _ = io.Copy(io.Discard, response.Body)
			_ = response.Body.Close()

			statuses <- response.StatusCode
		}()
	}

	answered := 0

	for range 20 {
		if <-statuses == http.StatusOK {
			answered++
		}
	}

	if answered != allowed {
		t.Errorf("answered %d questions, want %d", answered, allowed)
	}
}

func TestTwoCopiesShareTheCache(t *testing.T) {
	t.Parallel()

	ai := newFakeAI(t)
	first, dsn := startSeeded(t, ai, nil)
	second := startAPI(t, dsn, ai.URL, nil)
	v := newVisitor(t, first, "203.0.113.11")
	other := newVisitor(t, second, "203.0.113.12")
	fresh := v.ask(first, "Warm  FOOD in February?")

	cached := other.ask(second, "warm food in february")
	if names(cached) != names(fresh) || cached[0].data["cached"] != true || cached[0].data["id"] != fresh[0].data["id"] {
		t.Fatalf("second copy: events = %s, answer = %v", names(cached), cached[0].data)
	}

	if asked := ai.asked(); asked != 1 {
		t.Fatalf("the AI service was asked %d times", asked)
	}

	// An answer from before a field of "done" existed is still good.
	exec(t, first, `UPDATE answers SET body = (body::jsonb - 'decline_reason')::json`)

	if old := other.ask(second, "warm food in february"); names(old) != names(fresh) || old[len(old)-1].data["decline_reason"] != nil {
		t.Fatalf("an older cached answer: %v", old)
	}

	if asked := ai.asked(); asked != 1 {
		t.Fatalf("an older cached answer was not used: the AI service was asked %d times", asked)
	}

	asksAgain := func(what string, api *instance) {
		t.Helper()

		before := ai.asked()

		if got := v.ask(api, "warm food in february"); got[0].data["cached"] != false || ai.asked() != before+1 {
			t.Errorf("%s: the old answer was sent", what)
		}
	}

	exec(t, first, `BEGIN; UPDATE index_versions SET status = 'retired';
		INSERT INTO index_versions (model, dimensions, distance, status, created_at) VALUES ('new', 3, 'cosine', 'active', now()); COMMIT`)
	asksAgain("new index version", first)

	exec(t, first, `BEGIN; UPDATE index_versions SET status = 'retired' WHERE id = 2; UPDATE index_versions SET status = 'active' WHERE id = 1; COMMIT`)
	exec(t, first, `UPDATE answers SET created_at = created_at - interval '25 hours'`)
	asksAgain("a day later", first)

	// A new copy asks for the version at once. A running one does so within 30 seconds.
	ai.mu.Lock()
	ai.prompt = "2-bbbb"
	ai.mu.Unlock()

	third := startAPI(t, dsn, ai.URL, nil)
	v.csrf = newVisitorToken(t, v, third)
	asksAgain("new prompt version", third)
}

func newVisitorToken(t *testing.T, v *visitor, api *instance) string {
	t.Helper()

	var session struct {
		CSRFToken string `json:"csrf_token"`
	}

	v.json(api, http.MethodGet, "/v1/session", "", http.StatusOK, &session)

	return session.CSRFToken
}

func TestOnlyFullAnswersAreCached(t *testing.T) {
	t.Parallel()

	ai := newFakeAI(t)
	api, _ := startSeeded(t, ai, nil)
	v := newVisitor(t, api, "203.0.113.13")
	places := sse("places", oneLine(placesJSON()))

	ai.script("no model", events(sse("start", startNoModel), places, sse("done", doneSearch)))
	ai.script("daily", events(sse("start", startDaily), places, sse("done", doneSearch)))
	ai.script("breaks", events(writtenAnswer()[1:4]...))
	ai.script("no version", events(append(writtenAnswer()[1:5], sse("done", doneSearch))...))

	ai.script("too little held", events(sse("start", startWritten), places, sse("done", doneUnsupported)))

	partial := strings.Replace(doneAnswered, "{", `{"left_out":["words"],`, 1)
	ai.script("partial", events(append(writtenAnswer()[1:5], sse("done", partial))...))

	for _, text := range []string{"no model", "daily", "breaks", "no version", "too little held", "partial"} {
		v.ask(api, text)

		if got := v.ask(api, text); got[0].data["cached"] != false {
			t.Errorf("%s: a degraded answer came from the cache", text)
		}
	}

	ai.mu.Lock()
	ai.climate, ai.climateReply = http.StatusAccepted, `{"status":"unavailable","climate":null,"reason":"pending","retry_at":null}`
	ai.mu.Unlock()

	first := v.ask(api, "no climate for now")
	if place := first[1].data["places"].([]any)[0].(map[string]any)["place"].(map[string]any); place["climate"] != nil || place["climate_status"] != "unavailable" || place["climate_reason"] != "queued" {
		t.Errorf("place = %v", place)
	}

	ai.mu.Lock()
	ai.climate, ai.climateReply = http.StatusOK, ""
	ai.mu.Unlock()

	if got := v.ask(api, "no climate for now"); got[0].data["cached"] != false {
		t.Error("an answer without its climate came from the cache")
	}
}
