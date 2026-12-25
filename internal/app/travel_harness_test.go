//nolint:dupword,errchkjson,gocritic // SQL repeats NULL, and the texts are constants.
package app_test

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/cookiejar"
	"net/http/httptest"
	"net/url"
	"os"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/jmoiron/sqlx"

	"github.com/YashedP/TravelAmulet/internal/app"
	"github.com/YashedP/TravelAmulet/internal/config"
	"github.com/YashedP/TravelAmulet/internal/routes"
)

const (
	frontend    = "https://app.example.com"
	lisbonText  = "Lisbon has mild winters. Écoute – the café on the hill opens at noon."
	lisbonQuote = "the café on the hill opens at noon"
)

// migrating keeps goose, which has global state, to one database at a time.
//
//nolint:gochecknoglobals // Shared by every test in the package.
var migrating sync.Mutex

// travelDatabase makes a schema of its own with the migrations and a few places.
func travelDatabase(t *testing.T) string {
	t.Helper()

	dsn := os.Getenv("TRAVELAMULET_POSTGRES_TEST_DSN")
	if dsn == "" {
		t.Skip("TRAVELAMULET_POSTGRES_TEST_DSN is not set")
	}

	schema := "travelamulet_travel_test_" + strings.ReplaceAll(uuid.NewString(), "-", "")

	admin, err := sqlx.Open("pgx", dsn)
	if err != nil {
		t.Fatalf("open postgres: %v", err)
	}

	if _, err := admin.ExecContext(t.Context(), "CREATE SCHEMA "+schema); err != nil {
		t.Fatalf("create schema: %v", err)
	}

	t.Cleanup(func() {
		_, _ = admin.ExecContext(context.Background(), "DROP SCHEMA "+schema+" CASCADE")
		_ = admin.Close()
	})

	parsed, err := url.Parse(dsn)
	if err != nil {
		t.Fatalf("parse dsn: %v", err)
	}

	query := parsed.Query()
	query.Set("search_path", schema)
	parsed.RawQuery = query.Encode()

	return parsed.String()
}

const seed = `
	INSERT INTO places (id, page_id, title, url, kind, parent_id, country, breadcrumb) VALUES
		('wv-1', 1, 'Europe', 'https://en.wikivoyage.org/wiki/Europe', 'continent', NULL, NULL, 'Europe'),
		('wv-2', 2, 'Portugal', 'https://en.wikivoyage.org/wiki/Portugal', 'country', 'wv-1', 'Portugal', 'Europe > Portugal'),
		('wv-3', 3, 'Lisbon Region', 'https://en.wikivoyage.org/wiki/Lisbon_Region', 'region', 'wv-2', 'Portugal', 'x'),
		('wv-19798', 19798, 'Lisbon', 'https://en.wikivoyage.org/wiki/Lisbon', 'city', 'wv-3', 'Portugal', 'x'),
		('wv-5', 5, 'Tromsø', 'https://en.wikivoyage.org/wiki/Troms%C3%B8', 'city', NULL, 'Norway', 'x'),
		('wv-6', 6, 'Northern lights', 'https://en.wikivoyage.org/wiki/Northern_lights', 'topic', NULL, NULL, 'x');
	INSERT INTO article_versions (place_id, revision_id, revised_at, ingested_at, content_hash)
		SELECT id, 1000 + page_id, '2026-12-01T00:00:00Z'::timestamptz + page_id * interval '1 second', now(), '\x00' FROM places;
	INSERT INTO article_changes (change_key, page_id, revision_id, title, edited_at, read_at, stored_at, searchable_at, bytes_changed, section, note)
		SELECT 'rev:' || v.revision_id, p.page_id, v.revision_id, p.title, v.revised_at, now(), now(), now(), -7, 'Eat', 'closed <b>'
		FROM article_versions v JOIN places p ON p.id = v.place_id;
	INSERT INTO article_changes (change_key, page_id, revision_id, title, edited_at, read_at, stored_at, searchable_at) VALUES
		('log:77', 5, 1005, 'Tromso', '2026-11-30T00:00:00Z', now(), now(), now()),
		('rev:9001', 5, 9001, 'Tromsø', '2026-12-02T00:00:00Z', '2026-12-02T00:00:01Z', now(), NULL),
		('rev:9002', 404, 9002, 'Deleted', now(), now(), now(), now());
	INSERT INTO passages (id, place_id, revision_id, ordinal, title, breadcrumb, section_path, text, token_count, content_hash) VALUES
		('00000000-0000-4000-8000-000000000001', 'wv-19798', 20798, 0, 'Lisbon', 'x', '', 'Lisbon is the capital.', 5, '\x00'),
		('00000000-0000-4000-8000-000000000002', 'wv-19798', 20798, 1, 'Lisbon', 'x', 'Eat > Budget', '` + lisbonText + `', 5, '\x00'),
		('00000000-0000-4000-8000-000000000003', 'wv-19798', 20798, 2, 'Lisbon', 'x', 'See > Museums', 'Many museums.', 5, '\x00'),
		('00000000-0000-4000-8000-000000000004', 'wv-5', 1005, 0, 'Tromsø', 'x', '', 'The lights are often seen.', 5, '\x00');
	INSERT INTO index_versions (model, dimensions, distance, status, created_at) VALUES ('test', 3, 'cosine', 'active', now());
	INSERT INTO place_climates (place_id, spot_place_id, latitude, longitude, first_year, last_year, months, fetched_at)
		SELECT 'wv-19798', 'wv-19798', 0, 0, 2021, 2025, jsonb_agg('{"high_c": 15.4, "low_c": 8, "wet_days": 9}'::jsonb), now()
		FROM generate_series(1, 12);
	INSERT INTO users (id, email, created_at) VALUES ('ana', 'ana@example.com', now()), ('ben', 'ben@example.com', now());
`

// instance is one copy of the API on a real port.
type instance struct {
	*httptest.Server

	app *app.App
}

func startAPI(t *testing.T, dsn, aiURL string, change func(cfg *config.Config)) *instance {
	t.Helper()

	return startLimitedAPI(t, dsn, aiURL, 0, change)
}

// startLimitedAPI gives the server a limit for reading a request and for
// writing a reply, as the real one has. Zero is no limit.
func startLimitedAPI(t *testing.T, dsn, aiURL string, limit time.Duration, change func(cfg *config.Config)) *instance {
	t.Helper()

	cfg := &config.Config{
		AppName:               "Test App",
		AppEnv:                "development",
		AppURL:                "https://api.example.com",
		FrontendURL:           frontend,
		CORSAllowedOrigins:    []string{frontend},
		APIKeyPrefix:          "test",
		APIKeyHashPepper:      bytes.Repeat([]byte{7}, 32),
		AccessTokenExpiry:     5 * time.Minute,
		SessionExpiry:         time.Hour,
		AIServiceURL:          aiURL,
		DBDriver:              "pgx",
		DBConnection:          dsn,
		TrustedProxyCIDRs:     "127.0.0.0/8",
		ClientIPStrategy:      "cloudflare",
		AskRateLimitRequests:  1000,
		AskRateLimitWindow:    time.Minute,
		AskVisitorDailyWrites: 1000,
		AskTimeout:            20 * time.Second,
		AskCacheTTL:           24 * time.Hour,
		AskRetention:          72 * time.Hour,
		TripsPerUser:          3,

		APIKeyPerKeyRateLimitRequests:    100,
		APIKeyPerUserRateLimitRequests:   100,
		APIKeyFailedIPRateLimitRequests:  100,
		APIKeyFailedKeyRateLimitRequests: 100,
		APIKeyRateLimitWindow:            time.Minute,
		APIKeyFailedRateLimitWindow:      time.Minute,
	}
	if change != nil {
		change(cfg)
	}

	migrating.Lock()
	application, err := app.New(t.Context(), cfg)
	migrating.Unlock()

	if err != nil {
		t.Fatalf("start api: %v", err)
	}

	server := httptest.NewUnstartedServer(routes.SetupRoutes(application))
	server.Config.ReadTimeout = limit
	server.Config.WriteTimeout = limit
	server.Start()

	t.Cleanup(func() {
		server.Close()
		_ = application.Close()
	})

	return &instance{Server: server, app: application}
}

// startSeeded starts one copy on a database with the seed.
func startSeeded(t *testing.T, ai *fakeAI, change func(cfg *config.Config)) (*instance, string) {
	t.Helper()

	dsn := travelDatabase(t)
	api := startAPI(t, dsn, ai.URL, change)
	exec(t, api, seed)

	return api, dsn
}

func exec(t *testing.T, api *instance, query string) {
	t.Helper()

	if _, err := api.app.DB.ExecContext(t.Context(), query); err != nil {
		t.Fatalf("exec: %v", err)
	}
}

func count(t *testing.T, api *instance, query string) int {
	t.Helper()

	var rows int
	if err := api.app.DB.GetContext(t.Context(), &rows, query); err != nil {
		t.Fatalf("count: %v", err)
	}

	return rows
}

// visitor is a browser: it keeps cookies and sends the CSRF token.
type visitor struct {
	t      *testing.T
	client *http.Client
	ip     string
	csrf   string
}

func newVisitor(t *testing.T, api *instance, ip string) *visitor {
	t.Helper()

	jar, err := cookiejar.New(nil)
	if err != nil {
		t.Fatalf("make cookie jar: %v", err)
	}

	v := &visitor{t: t, client: &http.Client{Jar: jar}, ip: ip}

	var session struct {
		CSRFToken string `json:"csrf_token"`
	}

	v.json(api, http.MethodGet, "/v1/session", "", http.StatusOK, &session)
	v.csrf = session.CSRFToken

	return v
}

func signIn(t *testing.T, api *instance, userID string) *visitor {
	t.Helper()

	v := newVisitor(t, api, "203.0.113.50")

	token, err := api.app.AccessTokens.Issue(userID, uuid.NewString(), time.Now(), time.Now().Add(time.Hour))
	if err != nil {
		t.Fatalf("issue token: %v", err)
	}

	address, _ := url.Parse(api.URL)
	v.client.Jar.SetCookies(address, []*http.Cookie{{Name: api.app.AuthCookies.AccessTokenCookieName(), Value: token.Value, Path: "/"}})

	return v
}

func (v *visitor) do(ctx context.Context, api *instance, method, path, body string) *http.Response {
	v.t.Helper()

	response, err := v.try(ctx, api, method, path, body)
	if err != nil {
		v.t.Fatalf("%s %s: %v", method, path, err)
	}

	return response
}

// try is do for other goroutines than the test's own, which must not end the test.
func (v *visitor) try(ctx context.Context, api *instance, method, path, body string) (*http.Response, error) {
	request, err := http.NewRequestWithContext(ctx, method, api.URL+path, strings.NewReader(body))
	if err != nil {
		return nil, fmt.Errorf("build request: %w", err)
	}

	request.Header.Set("Origin", frontend)
	request.Header.Set("Cf-Connecting-Ip", v.ip)
	request.Header.Set("X-Csrf-Token", v.csrf)

	if method == http.MethodPatch {
		request.Header.Set("Content-Type", "application/merge-patch+json")
	}

	return v.client.Do(request) //nolint:wrapcheck // The caller reports it.
}

func (v *visitor) json(api *instance, method, path, body string, wantStatus int, into any) http.Header {
	v.t.Helper()

	response := v.do(v.t.Context(), api, method, path, body)

	defer func() { _ = response.Body.Close() }()

	raw, err := io.ReadAll(response.Body)
	if err != nil {
		v.t.Fatalf("read %s: %v", path, err)
	}

	if response.StatusCode != wantStatus {
		v.t.Fatalf("%s %s: status = %d, want %d; body = %s", method, path, response.StatusCode, wantStatus, raw)
	}

	if into != nil {
		if err := json.Unmarshal(raw, into); err != nil {
			v.t.Fatalf("decode %s: %v; body = %s", path, err, raw)
		}
	}

	return response.Header
}

func (v *visitor) problem(api *instance, method, path, body string, wantStatus int, wantCode string) http.Header {
	v.t.Helper()

	var problem struct {
		Code string `json:"code"`
	}

	header := v.json(api, method, path, body, wantStatus, &problem)
	if problem.Code != wantCode {
		v.t.Fatalf("%s %s: code = %q, want %q", method, path, problem.Code, wantCode)
	}

	return header
}

// event is one event as the browser got it.
type event struct {
	id   string
	name string
	data map[string]any
	at   time.Duration
}

func question(text string) string {
	body, _ := json.Marshal(map[string]string{"question": text})

	return string(body)
}

// ask asks and reads the whole stream.
func (v *visitor) ask(api *instance, text string) []event {
	v.t.Helper()

	started := time.Now()
	response := v.do(v.t.Context(), api, http.MethodPost, "/v1/answers", question(text))

	defer func() { _ = response.Body.Close() }()

	if response.StatusCode != http.StatusOK {
		body, _ := io.ReadAll(response.Body)
		v.t.Fatalf("ask: status = %d, body = %s", response.StatusCode, body)
	}

	for name, want := range map[string]string{
		"Content-Type":      "text/event-stream",
		"Cache-Control":     "no-store, no-transform",
		"X-Accel-Buffering": "no",
	} {
		if got := response.Header.Get(name); got != want {
			v.t.Errorf("%s = %q, want %q", name, got, want)
		}
	}

	return readEvents(v.t, response.Body, started)
}

func readEvents(t *testing.T, body io.Reader, started time.Time) []event {
	t.Helper()

	var (
		events  []event
		current event
	)

	lines := bufio.NewScanner(body)
	lines.Buffer(nil, 1<<20)

	for lines.Scan() {
		field, value, _ := strings.Cut(lines.Text(), ": ")

		switch field {
		case "id":
			current.id = value
		case "event":
			current.name = value
		case "data":
			if err := json.Unmarshal([]byte(value), &current.data); err != nil {
				t.Fatalf("event data is not one line of JSON: %v", err)
			}

			current.at = time.Since(started)
			events = append(events, current)
			current = event{}

			if want := strconv.Itoa(len(events)); events[len(events)-1].id != want {
				t.Fatalf("event id = %q, want %q", events[len(events)-1].id, want)
			}
		}
	}

	if err := lines.Err(); err != nil {
		t.Fatalf("read events: %v", err)
	}

	return events
}

func names(events []event) string {
	list := make([]string, 0, len(events))
	for _, event := range events {
		list = append(list, event.name)
	}

	return strings.Join(list, " ")
}

// fakeAI stands in for the Python service. A question chooses its script.
type fakeAI struct {
	*httptest.Server

	mu        sync.Mutex
	scripts   map[string]http.HandlerFunc
	questions int
	// requests holds the bodies of the questions, and traces their traceparent.
	requests []string
	traces   []string
	prompt   string
	climate  int
	// climateReply replaces the usual reply for every place.
	climateReply string
	search       http.HandlerFunc
	// behind is an AI service of the release before, set before the first question.
	behind bool
}

func newFakeAI(t *testing.T) *fakeAI {
	t.Helper()

	ai := &fakeAI{scripts: map[string]http.HandlerFunc{}, prompt: "1-aaaa", climate: http.StatusOK}
	mux := http.NewServeMux()
	answers := func(w http.ResponseWriter, r *http.Request) {
		body, _ := io.ReadAll(r.Body)

		var asked struct {
			Question string `json:"question"`
		}

		_ = json.Unmarshal(body, &asked)

		ai.mu.Lock()
		ai.questions++
		ai.requests = append(ai.requests, string(body))
		ai.traces = append(ai.traces, r.Header.Get("Traceparent"))
		script := ai.scripts[asked.Question]
		ai.mu.Unlock()

		if script == nil {
			script = events(writtenAnswer()...)
		}

		script(w, r)
	}
	mux.HandleFunc("POST /v2/answers", answers)
	mux.HandleFunc("POST /v3/answers", func(w http.ResponseWriter, r *http.Request) {
		if ai.behind {
			http.NotFound(w, r)

			return
		}

		answers(w, r)
	})

	version := func(w http.ResponseWriter, _ *http.Request) {
		ai.mu.Lock()
		defer ai.mu.Unlock()

		if ai.prompt == "" {
			http.NotFound(w, nil)

			return
		}

		_, _ = fmt.Fprintf(w, `{"prompt_version":%q,"model":"test-model","index_version":1}`, ai.prompt)
	}
	mux.HandleFunc("GET /v2/answers/version", version)
	mux.HandleFunc("GET /v3/answers/version", func(w http.ResponseWriter, r *http.Request) {
		if ai.behind {
			http.NotFound(w, r)

			return
		}

		version(w, r)
	})
	mux.HandleFunc("POST /v1/search", func(w http.ResponseWriter, r *http.Request) {
		ai.mu.Lock()
		search := ai.search
		ai.mu.Unlock()

		if search != nil {
			search(w, r)

			return
		}

		_, _ = io.WriteString(w, `{"version":"hybrid_rerank","index":{"id":1,"model":"test"},"stage_seconds":{},"places":[
			{"id":"wv-5","title":"Tromsø","passages":[{"id":"00000000-0000-4000-8000-000000000004","section_path":"","text":"The lights are often seen.","score":1}]},
			{"id":"wv-6","title":"Northern lights","passages":[]}]}`)
	})
	mux.HandleFunc("GET /v1/places/{id}/climate", func(w http.ResponseWriter, r *http.Request) {
		ai.mu.Lock()
		defer ai.mu.Unlock()

		w.WriteHeader(ai.climate)

		if ai.climateReply != "" {
			_, _ = io.WriteString(w, ai.climateReply)

			return
		}

		if r.PathValue("id") != "wv-19798" {
			_, _ = io.WriteString(w, `{"status":"unavailable","climate":null,"reason":"no_location","message":"x"}`)

			return
		}

		months := strings.TrimSuffix(strings.Repeat(`{"month":1,"high_c":15.4,"low_c":8.1,"high_f":60,"low_f":46,"wet_days":9},`, 12), ",")
		_, _ = io.WriteString(w, `{"status":"ok","climate":{"at":null,"months":[`+months+`],"first_year":2021,"last_year":2025,"source":"Open-Meteo.com","source_url":"https://open-meteo.com/"}}`)
	})
	mux.HandleFunc("GET /v1/places/{id}/advisory", func(w http.ResponseWriter, _ *http.Request) {
		_, _ = io.WriteString(w, `{"status":"ok","advisory":{"country":"Portugal","level":1,"label":"Exercise Normal Precautions","reason":null,
			"summary":"x","url":"https://travel.state.gov/portugal","issued_at":"2026-07-06T20:00:00-04:00","checked_at":"2026-12-23T06:00:00.123456Z","age_hours":1.5,"stale":false}}`)
	})

	ai.Server = httptest.NewServer(mux)
	t.Cleanup(ai.Close)

	return ai
}

func (ai *fakeAI) script(question string, handler http.HandlerFunc) {
	ai.mu.Lock()
	defer ai.mu.Unlock()

	ai.scripts[question] = handler
}

// asked is how many questions reached the AI service.
func (ai *fakeAI) asked() int {
	ai.mu.Lock()
	defer ai.mu.Unlock()

	return ai.questions
}

// events writes a stream, each part flushed on its own.
func events(parts ...string) http.HandlerFunc {
	return func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "text/event-stream")

		for _, part := range parts {
			_, _ = io.WriteString(w, part)
			_ = http.NewResponseController(w).Flush()
		}
	}
}

func sse(name, data string) string {
	return "event: " + name + "\ndata: " + data + "\n\n"
}

const (
	startWritten    = `{"mode":"written","reason":null,"resets_at":null,"month":2,"phrases":[],"needs":[{"id":"warm","label":"Warm","kind":"weather"},{"id":"food","label":"Food","kind":"guide"}]}`
	startNoModel    = `{"mode":"search_only","reason":"model_unavailable","resets_at":null,"month":null,"phrases":[],"needs":[]}`
	startDaily      = `{"mode":"search_only","reason":"daily_limit","resets_at":"2026-12-24T00:00:00Z","month":null,"phrases":[],"needs":[]}`
	lead0           = `{"index":0,"text":"Lisbon fits best. ","cite":null}`
	passage2        = "00000000-0000-4000-8000-000000000002"
	doneAnswered    = `{"outcome":"answered","not_checked":"Flights are not checked.","versions":{"prompt_version":"1-aaaa","model":"test-model","index_version":1}}`
	doneSearch      = `{"outcome":"answered","not_checked":"Prices are not checked.","versions":{"prompt_version":null,"model":null,"index_version":1}}`
	doneUnsupported = `{"outcome":"no_information","not_checked":"Not clearly answered.","decline_reason":"not_supported","versions":{"prompt_version":"1-aaaa","model":"test-model","index_version":1}}`
	doneNothing     = `{"outcome":"no_information","not_checked":"Nobody knows it.","decline_reason":"unknown_place","versions":{"prompt_version":"1-aaaa","model":"test-model","index_version":1}}`
)

// quoteStart is where the quote begins, in code points. In bytes it is later.
func quoteStart() int {
	return len([]rune(lisbonText[:strings.Index(lisbonText, lisbonQuote)]))
}

func citeJSON() string {
	return fmt.Sprintf(`{"passage_id":%q,"start":%d,"end":%d,"quote":%q}`,
		passage2, quoteStart(), quoteStart()+len([]rune(lisbonQuote)), lisbonQuote)
}

func placesJSON() string {
	return `{"places":[{"place_id":"wv-19798","matches":[` + citeJSON() + `,{"passage_id":"` + passage2 + `","start":0,"end":3,"quote":"wrong"}]},{"place_id":"wv-404","matches":[]}],
	"passages":[{"id":"` + passage2 + `","source":"wikivoyage","place_id":"wv-19798","section_path":"Eat > Budget","text":"` + lisbonText + `"},
	{"id":"adv-pt","source":"advisory","place_id":"wv-19798","section_path":"","text":"Take care.","country":"Portugal","url":"https://travel.state.gov/portugal","issued_at":"2026-07-07T00:00:00Z"}]}`
}

func claimJSON() string {
	return `{"place_id":"wv-19798","need_id":"food","kind":"support","text":"A café opens at noon.","cite":` + citeJSON() + `}`
}

func oneLine(text string) string {
	return strings.NewReplacer("\n", "", "\t", "").Replace(text)
}

func writtenAnswer() []string {
	return []string{
		": hello\n\n",
		sse("start", startWritten),
		sse("places", oneLine(placesJSON())),
		sse("lead", lead0),
		sse("claim", claimJSON()),
		sse("done", doneAnswered),
	}
}
