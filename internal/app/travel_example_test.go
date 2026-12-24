package app_test

import (
	"net/http"
	"testing"
	"time"

	"github.com/YashedP/TravelAmulet/internal/config"
	"github.com/YashedP/TravelAmulet/internal/model"
)

const (
	examplePath   = "/v1/answers/example"
	firstExample  = "Learning to surf in Central America in July"
	secondExample = "Small towns in Japan with hot springs"
	thirdExample  = "Vineyards you can visit by bicycle"
	// The database's clock says when an example is due.
	exampleIsDue = `UPDATE example_answer SET next_try_at = now() - interval '1 minute'`
)

// threePlaces has a quote for each place.
const threePlaces = `{"places":[
	{"place_id":"wv-19798","matches":[{"passage_id":"p1","start":0,"end":6,"quote":"Lisbon"}]},
	{"place_id":"wv-5","matches":[{"passage_id":"p2","start":0,"end":3,"quote":"The"}]},
	{"place_id":"wv-2","matches":[{"passage_id":"p3","start":0,"end":3,"quote":"See"}]}],
	"passages":[{"id":"p1","source":"wikivoyage","place_id":"wv-19798","section_path":"","text":"Lisbon is the capital."},
	{"id":"p2","source":"wikivoyage","place_id":"wv-5","section_path":"","text":"The lights are often seen."},
	{"id":"p3","source":"wikivoyage","place_id":"wv-2","section_path":"","text":"See the coast."}]}`

func threeClaims() string {
	claim := func(place, passage, end, quote string) string {
		return sse("claim", `{"place_id":"`+place+`","need_id":"food","kind":"support","text":"It is.","cite":{"passage_id":"`+
			passage+`","start":0,"end":`+end+`,"quote":"`+quote+`"}}`)
	}

	return claim("wv-19798", "p1", "6", "Lisbon") + claim("wv-5", "p2", "3", "The") + claim("wv-2", "p3", "3", "See")
}

func refresh(t *testing.T, api *instance, wantMade bool) {
	t.Helper()

	if made, err := api.app.ExampleRefresh.Refresh(t.Context()); err != nil || made != wantMade {
		t.Fatalf("refresh = %v, %v; want %v", made, err, wantMade)
	}
}

func TestExampleAnswer(t *testing.T) {
	t.Parallel()

	ai := newFakeAI(t)
	// Not one question is allowed to a visitor, and the example does not need any.
	api, dsn := startSeeded(t, ai, func(cfg *config.Config) { cfg.AskVisitorDailyWrites = 0 })
	v := newVisitor(t, api, "203.0.113.60")
	searched := func(places string) http.HandlerFunc {
		return events(sse("start", startNoModel), sse("places", oneLine(places)), sse("done", doneSearch))
	}
	read := func() model.ExampleAnswer {
		t.Helper()

		var example model.ExampleAnswer

		v.json(api, http.MethodGet, examplePath, "", http.StatusOK, &example)

		return example
	}

	v.problem(api, http.MethodGet, examplePath, "", http.StatusNotFound, "example_not_ready")

	// One place is too few, so the next question is asked.
	ai.script(firstExample, searched(placesJSON()))
	ai.script(secondExample, searched(threePlaces))
	refresh(t, api, true)

	first := read()
	if first.Question != secondExample || len(first.Places) != 3 || first.Mode != model.AnswerModeSearchOnly || !first.GeneratedAt.Equal(first.CreatedAt.Time) {
		t.Fatalf("example = %+v", first)
	}

	if used := count(t, api, "SELECT (SELECT COUNT(*) FROM ask_rate_limits) + (SELECT COUNT(*) FROM visitor_answers)"); used != 0 {
		t.Errorf("the example used %d of the visitors' counters", used)
	}

	// Another copy of the API does not make it again on the same day.
	refresh(t, startAPI(t, dsn, ai.URL, nil), false)

	// The first question is good now, and comes first.
	ai.script(firstExample, searched(threePlaces))
	exec(t, api, exampleIsDue)
	refresh(t, api, true)

	second := read()
	if second.Question != firstExample {
		t.Errorf("question = %q", second.Question)
	}

	// Whoever still has the old page can open the old answer.
	v.json(api, http.MethodGet, "/v1/answers/"+first.ID, "", http.StatusOK, nil)

	// A refresh that fails, or finds nothing good, keeps the old one.
	for _, broken := range []http.HandlerFunc{
		events(sse("start", startNoModel), sse("error", `{"code":"timeout"}`)),
		events(sse("start", startNoModel), sse("done", doneNothing)),
		http.NotFound,
	} {
		for _, question := range []string{firstExample, secondExample, thirdExample} {
			ai.script(question, broken)
		}

		exec(t, api, exampleIsDue)
		refresh(t, api, true)

		if kept := read(); kept.ID != second.ID {
			t.Errorf("a bad example replaced a good one: %+v", kept)
		}
	}

	// A shared cache may keep the example, so nobody gets a cookie with it, and above all not who has none yet.
	stranger := &visitor{t: t, client: &http.Client{}, ip: "203.0.113.64"}

	header := stranger.json(api, http.MethodGet, examplePath, "", http.StatusOK, nil)
	if header.Get("Cache-Control") != "public, max-age=300" || header.Get("Set-Cookie") != "" || header.Get("ETag") == "" {
		t.Errorf("headers = %v", header)
	}
}

func TestExampleAnswerWithAModel(t *testing.T) {
	t.Parallel()

	ai := newFakeAI(t)
	api, _ := startSeeded(t, ai, nil)
	v := newVisitor(t, api, "203.0.113.61")
	places := sse("places", oneLine(threePlaces))

	ai.script(firstExample, events(sse("start", startWritten), places, threeClaims(), sse("done", doneAnswered)))
	refresh(t, api, true)

	var written, now model.ExampleAnswer

	v.json(api, http.MethodGet, examplePath, "", http.StatusOK, &written)

	if written.Mode != model.AnswerModeWritten || len(written.Claims) != 3 {
		t.Fatalf("example = %+v", written)
	}

	// Search results do not take the place of a written answer, and a try that used the model is the day's only one.
	fails := sse("mode", `{"mode":"search_only","reason":"model_unavailable","resets_at":null}`)
	ai.script(firstExample, events(sse("start", startWritten), places, fails, sse("done", doneSearch)))
	exec(t, api, exampleIsDue)

	asked := ai.asked()

	refresh(t, api, true)
	refresh(t, api, false)

	if again := ai.asked() - asked; again != 1 {
		t.Errorf("the model was asked %d times", again)
	}

	v.json(api, http.MethodGet, examplePath, "", http.StatusOK, &now)

	if now.ID != written.ID {
		t.Errorf("search results replaced a written answer")
	}

	if hours := count(t, api, `SELECT round(extract(epoch FROM next_try_at - now()) / 3600) FROM example_answer`); hours != 24 {
		t.Errorf("next try in %d hours", hours)
	}
}

func TestExampleAnswerOutlivesItsTime(t *testing.T) {
	t.Parallel()

	ai := newFakeAI(t)
	api, _ := startSeeded(t, ai, nil)
	v := newVisitor(t, api, "203.0.113.62")

	ai.script(firstExample, events(sse("start", startNoModel), sse("places", oneLine(threePlaces)), sse("done", doneSearch)))
	refresh(t, api, true)
	v.ask(api, "food")

	// Four days without a running API.
	exec(t, api, `UPDATE answers SET created_at = created_at - interval '4 days', expires_at = expires_at - interval '4 days'`)

	go api.app.TravelCleanup.Run(t.Context())

	deadline := time.Now().Add(20 * time.Second)
	for count(t, api, "SELECT COUNT(*) FROM answers") > 1 && time.Now().Before(deadline) {
		time.Sleep(20 * time.Millisecond)
	}

	var (
		example model.ExampleAnswer
		same    model.KeptAnswer
	)

	v.json(api, http.MethodGet, examplePath, "", http.StatusOK, &example)
	v.json(api, http.MethodGet, "/v1/answers/"+example.ID, "", http.StatusOK, &same)

	if left := time.Until(same.ExpiresAt.Time); left < 72*time.Hour || !same.ExpiresAt.Equal(example.ExpiresAt.Time) {
		t.Errorf("the example expires in %s", left)
	}

	if age := time.Since(example.GeneratedAt.Time); age < 95*time.Hour {
		t.Errorf("the example says that it is %s old", age)
	}

	if kept := count(t, api, "SELECT COUNT(*) FROM answers"); kept != 1 {
		t.Errorf("%d answers are kept", kept)
	}
}

func TestAnswersSayWhenTheyExpire(t *testing.T) {
	t.Parallel()

	ai := newFakeAI(t)
	api, _ := startSeeded(t, ai, nil)
	v := newVisitor(t, api, "203.0.113.63")

	head := v.ask(api, "food")[0].data
	id, _ := head["id"].(string)

	var whole map[string]any

	v.json(api, http.MethodGet, "/v1/answers/"+id, "", http.StatusOK, &whole)

	at, _ := head["created_at"].(string)

	created, err := time.Parse(time.RFC3339, at)
	if err != nil {
		t.Fatal(err)
	}

	if want := created.Add(72 * time.Hour).UTC().Format(time.RFC3339); head["expires_at"] != want || whole["expires_at"] != want {
		t.Errorf("expires_at = %v and %v, want %s", head["expires_at"], whole["expires_at"], want)
	}

	// The same answer an hour later still ends when it did.
	exec(t, api, `UPDATE answers SET created_at = created_at - interval '1 hour', expires_at = expires_at - interval '1 hour'`)

	again := v.ask(api, "food")[0].data
	if want := created.Add(71 * time.Hour).UTC().Format(time.RFC3339); again["cached"] != true || again["expires_at"] != want {
		t.Errorf("cached answer: %v, want expires_at %s", again, want)
	}

	if kept := count(t, api, `SELECT COUNT(*) FROM answers WHERE body::text LIKE '%expires_at%'`); kept != 0 {
		t.Error("the end of an answer became a part of it, and trips copy it")
	}
}
