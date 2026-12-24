//nolint:forcetypeassert // Answers are checked as the JSON they are.
package app_test

import (
	"io"
	"net/http"
	"reflect"
	"strings"
	"testing"
	"time"

	"github.com/google/uuid"

	"github.com/YashedP/TravelAmulet/internal/model"
	"github.com/YashedP/TravelAmulet/internal/service"
)

func saveBody(answerID string) string {
	return `{"answer_id":"` + answerID + `"}`
}

func TestTrips(t *testing.T) {
	t.Parallel()

	ai := newFakeAI(t)
	api, _ := startSeeded(t, ai, nil)
	ana := signIn(t, api, "ana")
	ben := signIn(t, api, "ben")
	answer := ana.ask(api, "food")[0].data["id"].(string)

	var trip, again model.TripSummary

	ana.json(api, http.MethodPost, "/v1/trips", saveBody(answer), http.StatusCreated, &trip)
	ana.json(api, http.MethodPost, "/v1/trips", saveBody(answer), http.StatusOK, &again)

	if trip.ID != again.ID || trip.Question != "food" || *trip.Month != 2 || trip.Name != nil || len(trip.Places) != 1 || *trip.Places[0].HighC != 15.4 {
		t.Fatalf("trip = %+v, again = %+v", trip, again)
	}

	path := "/v1/trips/" + trip.ID

	var before, after, shown map[string]any

	ana.json(api, http.MethodGet, path, "", http.StatusOK, &before)
	ana.json(api, http.MethodGet, "/v1/answers/"+answer, "", http.StatusOK, &shown)

	// The trip stays when the answer goes.
	delete(shown, "expires_at")

	if !reflect.DeepEqual(before["answer"], any(shown)) {
		t.Errorf("trip's answer = %v, want what was shown", before["answer"])
	}

	// Everything the answer was made from changes or goes away.
	exec(t, api, `UPDATE place_climates SET months = '[]'; DELETE FROM passages; DELETE FROM answers;
		UPDATE places SET title = 'Renamed', slug = 'renamed' WHERE id = 'wv-19798'`)
	ana.json(api, http.MethodGet, path, "", http.StatusOK, &after)

	if !reflect.DeepEqual(before, after) {
		t.Errorf("saved trip changed: %v", after)
	}

	if versions := count(t, api, "SELECT COUNT(*) FROM trips WHERE prompt_version = '1-aaaa' AND model = 'test-model' AND index_version = 1"); versions != 1 {
		t.Error("the versions behind the answer are not kept")
	}

	// Somebody else's trip does not exist.
	for _, call := range []struct{ method, path, body string }{
		{http.MethodGet, path, ""},
		{http.MethodPatch, path, `{"name":"mine"}`},
		{http.MethodDelete, path, ""},
		{http.MethodPost, path + "/restore", ""},
	} {
		ben.problem(api, call.method, call.path, call.body, http.StatusNotFound, "trip_not_found")
	}

	ana.json(api, http.MethodPatch, path, `{"name":"  Winter sun "}`, http.StatusOK, &trip)

	if trip.Name == nil || *trip.Name != "Winter sun" {
		t.Errorf("renamed trip = %+v", trip)
	}

	ana.problem(api, http.MethodPatch, path, `{"name":"`+strings.Repeat("x", 121)+`"}`, http.StatusUnprocessableEntity, "validation_error")
	ana.problem(api, http.MethodPatch, path, `{"name":"a\u0000b"}`, http.StatusUnprocessableEntity, "validation_error")
	ana.problem(api, http.MethodPatch, path, `{"answer_id":"x"}`, http.StatusBadRequest, "bad_request")

	ana.json(api, http.MethodDelete, path, "", http.StatusNoContent, nil)
	ana.problem(api, http.MethodGet, path, "", http.StatusNotFound, "trip_not_found")
	ana.problem(api, http.MethodDelete, path, "", http.StatusNotFound, "trip_not_found")
	ben.problem(api, http.MethodPost, path+"/restore", "", http.StatusNotFound, "trip_not_found")

	var restored model.TripSummary

	ana.json(api, http.MethodPost, path+"/restore", "", http.StatusOK, &restored)
	ana.json(api, http.MethodPost, path+"/restore", "", http.StatusOK, &restored)

	if !reflect.DeepEqual(restored, trip) {
		t.Errorf("restored = %+v, want %+v", restored, trip)
	}

	ana.json(api, http.MethodDelete, path, "", http.StatusNoContent, nil)
	exec(t, api, "UPDATE trips SET deleted_at = deleted_at - interval '11 minutes'")
	ana.problem(api, http.MethodPost, path+"/restore", "", http.StatusNotFound, "trip_not_found")

	anonymous := newVisitor(t, api, "203.0.113.30")
	anonymous.problem(api, http.MethodGet, "/v1/trips", "", http.StatusUnauthorized, "unauthorized")
	anonymous.problem(api, http.MethodPost, "/v1/trips", saveBody(answer), http.StatusUnauthorized, "unauthorized")

	ana.csrf = "wrong"
	ana.problem(api, http.MethodPost, "/v1/trips", saveBody(answer), http.StatusForbidden, "invalid_csrf_token")
}

func TestTripsWhatCanBeSavedAndHowMany(t *testing.T) {
	t.Parallel()

	ai := newFakeAI(t)
	ai.script("search", events(sse("start", startNoModel), sse("places", oneLine(placesJSON())), sse("done", doneSearch)))
	ai.script("nothing", events(sse("start", startWritten), sse("done", doneNothing)))

	api, _ := startSeeded(t, ai, nil)
	ana := signIn(t, api, "ana")
	id := func(text string) string { return ana.ask(api, text)[0].data["id"].(string) }

	ana.problem(api, http.MethodPost, "/v1/trips", saveBody(id("search")), http.StatusConflict, "answer_not_written")
	ana.problem(api, http.MethodPost, "/v1/trips", saveBody(id("nothing")), http.StatusConflict, "answer_not_written")
	ana.problem(api, http.MethodPost, "/v1/trips", saveBody(uuid.NewString()), http.StatusNotFound, "answer_not_found")
	ana.problem(api, http.MethodPost, "/v1/trips", saveBody("x"), http.StatusNotFound, "answer_not_found")
	ana.problem(api, http.MethodPost, "/v1/trips", `{}`, http.StatusUnprocessableEntity, "validation_error")

	var last model.TripSummary
	for _, text := range []string{"a", "b", "c"} {
		ana.json(api, http.MethodPost, "/v1/trips", saveBody(id(text)), http.StatusCreated, &last)
	}

	extra := id("d")
	ana.problem(api, http.MethodPost, "/v1/trips", saveBody(extra), http.StatusConflict, "trip_limit_reached")

	// The three were saved within a second, so the pages also order by id.
	seen := map[string]bool{}
	cursor := ""

	for range 3 {
		var page model.TripListResponse

		ana.json(api, http.MethodGet, "/v1/trips?limit=1&cursor="+cursor, "", http.StatusOK, &page)

		if len(page.Items) != 1 {
			t.Fatalf("page = %+v", page)
		}

		seen[page.Items[0].Question] = true

		if page.NextCursor != nil {
			cursor = *page.NextCursor
		}
	}

	if len(seen) != 3 {
		t.Errorf("listed %v", seen)
	}

	ana.problem(api, http.MethodGet, "/v1/trips?cursor=x", "", http.StatusUnprocessableEntity, "validation_error")

	ana.json(api, http.MethodDelete, "/v1/trips/"+last.ID, "", http.StatusNoContent, nil)
	ana.json(api, http.MethodPost, "/v1/trips", saveBody(extra), http.StatusCreated, nil)
	ana.problem(api, http.MethodPost, "/v1/trips/"+last.ID+"/restore", "", http.StatusConflict, "trip_limit_reached")

	// Deleting the account takes the trips along.
	exec(t, api, "DELETE FROM users WHERE id = 'ana'")

	if left := count(t, api, "SELECT COUNT(*) FROM trips"); left != 0 {
		t.Errorf("%d trips are left without an owner", left)
	}
}

func TestAPIKeysReachTripsByAction(t *testing.T) {
	t.Parallel()

	ai := newFakeAI(t)
	api, _ := startSeeded(t, ai, nil)
	ana := signIn(t, api, "ana")
	answer := ana.ask(api, "food")[0].data["id"].(string)

	call := func(action, method, path, body string) int {
		t.Helper()

		key, err := api.app.APIKeyService.Create(t.Context(), service.APIKeyCreateInput{UserID: "ana", Name: action, Actions: []string{action}})
		if err != nil {
			t.Fatalf("create api key: %v", err)
		}

		request, _ := http.NewRequestWithContext(t.Context(), method, api.URL+path, strings.NewReader(body))
		request.Header.Set("Authorization", "Bearer "+key.Secret)

		response, err := http.DefaultClient.Do(request)
		if err != nil {
			t.Fatalf("call with api key: %v", err)
		}

		_, _ = io.Copy(io.Discard, response.Body)
		_ = response.Body.Close()

		return response.StatusCode
	}

	for _, test := range []struct {
		action, method, path, body string
		want                       int
	}{
		{"account:read", http.MethodGet, "/v1/trips", "", http.StatusForbidden},
		{"trips:read", http.MethodPost, "/v1/trips", saveBody(answer), http.StatusForbidden},
		{"trips:write", http.MethodPost, "/v1/trips", saveBody(answer), http.StatusCreated},
		{"trips:write", http.MethodGet, "/v1/trips", "", http.StatusOK},
		{"trips:read", http.MethodGet, "/v1/trips", "", http.StatusOK},
		{"trips:write", http.MethodPost, "/v1/answers", question("food"), http.StatusForbidden},
	} {
		if got := call(test.action, test.method, test.path, test.body); got != test.want {
			t.Errorf("%s %s with %s: status = %d, want %d", test.method, test.path, test.action, got, test.want)
		}
	}
}

func TestCleanupKeepsWhatIsInUse(t *testing.T) {
	t.Parallel()

	ai := newFakeAI(t)
	api, _ := startSeeded(t, ai, nil)
	ana := signIn(t, api, "ana")

	for _, text := range []string{"old", "new"} {
		ana.json(api, http.MethodPost, "/v1/trips", saveBody(ana.ask(api, text)[0].data["id"].(string)), http.StatusCreated, nil)
	}

	exec(t, api, `
		UPDATE answers SET expires_at = now() - interval '1 second' WHERE body->>'question' = 'old';
		UPDATE trips SET deleted_at = now() - interval '1 hour' WHERE summary->>'question' = 'old';
		UPDATE trips SET deleted_at = now() WHERE summary->>'question' = 'new';
		INSERT INTO ask_rate_limits VALUES ('\x01', now() - interval '1 second'), ('\x02', now() + interval '1 hour');
		INSERT INTO visitor_answers VALUES (current_date - 3, '\x01', 1)`)

	// It cleans once at the start and then waits.
	go api.app.TravelCleanup.Run(t.Context())

	const left = `SELECT (SELECT COUNT(*) FROM answers) * 1000 + (SELECT COUNT(*) FROM trips) * 100
		+ (SELECT COUNT(*) FROM ask_rate_limits WHERE length(visitor) = 1) * 10 + (SELECT COUNT(*) FROM visitor_answers)`

	deadline := time.Now().Add(5 * time.Second)
	for count(t, api, left) != 1111 {
		if time.Now().After(deadline) {
			t.Fatalf("left = %d, want one of each", count(t, api, left))
		}

		time.Sleep(20 * time.Millisecond)
	}
}
