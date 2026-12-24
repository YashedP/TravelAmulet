//nolint:forcetypeassert,goconst,gocyclo,gosmopolitan // One page is checked in every state, and names are in many scripts.
package app_test

import (
	"net/http"
	"strings"
	"testing"
	"time"

	"github.com/YashedP/TravelAmulet/internal/model"
)

func TestPlacePage(t *testing.T) {
	t.Parallel()

	ai := newFakeAI(t)
	api, _ := startSeeded(t, ai, nil)
	v := newVisitor(t, api, "203.0.113.20")

	var page model.PlacePage

	header := v.json(api, http.MethodGet, "/v1/places/lisbon", "", http.StatusOK, &page)

	if page.Place.Name != "Lisbon" || page.Place.Climate == nil || len(page.Place.Climate.Months) != 12 || page.Place.Climate.Source == "" {
		t.Errorf("place = %+v", page.Place)
	}

	if page.Place.Advisory == nil || page.Place.Advisory.CheckedAt.String() != "2026-12-23T06:00:00Z" {
		t.Errorf("advisory = %+v", page.Place.Advisory)
	}

	steps := make([]string, 0, len(page.Breadcrumb))
	for _, crumb := range page.Breadcrumb {
		step := "-"
		if crumb.ID != nil {
			step = *crumb.ID
		}

		steps = append(steps, step)
	}

	if got := strings.Join(steps, " "); got != "- portugal lisbon-region lisbon" {
		t.Errorf("breadcrumb = %s", got)
	}

	if len(page.Passages) != 3 || page.Passages[0].Section != "Introduction" || len(page.Cites) != 0 || page.Question != nil {
		t.Errorf("page = %+v", page)
	}

	// A shared cache may keep the page, so it must not hold a cookie.
	if header.Get("Cache-Control") != "public, max-age=300" || header.Get("Set-Cookie") != "" || header.Get("Vary") != "Origin" {
		t.Errorf("headers = %v", header)
	}

	request, _ := http.NewRequestWithContext(t.Context(), http.MethodGet, api.URL+"/v1/places/lisbon", nil)
	request.Header.Set("If-None-Match", header.Get("ETag"))

	response, err := http.DefaultClient.Do(request)
	if err != nil {
		t.Fatalf("get place again: %v", err)
	}

	_ = response.Body.Close()

	if response.StatusCode != http.StatusNotModified || response.Header.Get("Vary") != "Origin" || response.Header.Get("Set-Cookie") != "" {
		t.Errorf("same version: status = %d, headers = %v", response.StatusCode, response.Header)
	}

	answer := v.ask(api, "food")[0].data["id"].(string)
	header = v.json(api, http.MethodGet, "/v1/places/lisbon?answer="+answer, "", http.StatusOK, &page)

	if len(page.Cites) != 1 || page.Cites[0].Quote != lisbonQuote || page.Question == nil || *page.Question != "food" {
		t.Errorf("page with answer = %+v", page)
	}

	if header.Get("Cache-Control") != "private, no-store" {
		t.Errorf("page with answer: Cache-Control = %q", header.Get("Cache-Control"))
	}

	page = model.PlacePage{}
	v.json(api, http.MethodGet, "/v1/places/lisbon?answer=ffffffff-ffff-4fff-8fff-ffffffffffff", "", http.StatusOK, &page)

	if len(page.Cites) != 0 || page.Question != nil {
		t.Errorf("page with an expired answer = %+v", page)
	}

	// A country without a region, a town without a climate, and accents.
	v.json(api, http.MethodGet, "/v1/places/tromso", "", http.StatusOK, &page)

	if page.Place.Climate != nil || page.Place.ClimateStatus != model.ClimateNoLocation || page.Place.Region != nil {
		t.Errorf("place = %+v", page.Place)
	}

	for _, id := range []string{"atlantis", "wv-19798", "Lisbon", "northern-lights", "europe", "lisbon%00", strings.Repeat("a", 400)} {
		header := v.problem(api, http.MethodGet, "/v1/places/"+id, "", http.StatusNotFound, "place_not_found")
		if header.Get("Cache-Control") != "" {
			t.Errorf("%s: a missing place may be kept", id)
		}
	}

	ai.Close()

	header = v.json(api, http.MethodGet, "/v1/places/lisbon", "", http.StatusOK, &page)
	if page.Place.ClimateStatus != model.ClimateUnavailable || page.Place.AdvisoryStatus != model.AdvisoryUnavailable || header.Get("Cache-Control") != "private, no-store" {
		t.Errorf("without the AI service: place = %+v, Cache-Control = %q", page.Place, header.Get("Cache-Control"))
	}
}

func TestFeaturedPlacesAndChanges(t *testing.T) {
	t.Parallel()

	ai := newFakeAI(t)
	api, _ := startSeeded(t, ai, nil)
	v := newVisitor(t, api, "203.0.113.21")

	var featured model.FeaturedPlacesResponse

	header := v.json(api, http.MethodGet, "/v1/places/featured", "", http.StatusOK, &featured)
	if len(featured.Places) != 1 || featured.Places[0].ID != "lisbon" || featured.Places[0].Climate.Months[11].HighC != 15.4 {
		t.Errorf("featured = %+v", featured)
	}

	if header.Get("Cache-Control") != "public, max-age=3600" {
		t.Errorf("Cache-Control = %q", header.Get("Cache-Control"))
	}

	var (
		seen   []string
		cursor string
	)

	for {
		var page model.ChangeListResponse

		v.json(api, http.MethodGet, "/v1/changes?limit=2&cursor="+cursor, "", http.StatusOK, &page)

		// The seed's other changes were not read from the live feed.
		if page.CompleteSince == nil || page.CompleteSince.Format(time.RFC3339) != "2026-12-02T00:00:00Z" {
			t.Errorf("complete since = %v", page.CompleteSince)
		}

		for _, change := range page.Items {
			id := "-"
			if change.PlaceID != nil {
				id = *change.PlaceID
			}

			seen = append(seen, id)

			if revision, edited := strings.CutPrefix(change.ID, "rev-"); edited {
				if *change.Section != "Eat" || *change.Bytes != -7 || change.URL != "https://en.wikivoyage.org/w/index.php?diff="+revision {
					t.Errorf("edit = %+v", change)
				}
			} else if change.Note != nil || change.Bytes != nil || change.Article != "Tromsø" || !strings.HasSuffix(change.URL, "?title=Special:Log&logid=77") {
				t.Errorf("move = %+v", change)
			}
		}

		if page.NextCursor == nil {
			break
		}

		cursor = *page.NextCursor
	}

	if got := strings.Join(seen, " "); got != "lisbon - tromso lisbon-region portugal - tromso" {
		t.Errorf("changes = %s", got)
	}

	for _, query := range []string{"limit=0", "limit=101", "limit=x", "cursor=%21", "cursor=eA"} {
		v.problem(api, http.MethodGet, "/v1/changes?"+query, "", http.StatusUnprocessableEntity, "validation_error")
	}
}

// Hypotheses: two articles get one address, or a rename breaks a link.
func TestPlaceAddressesAreUniqueAndStable(t *testing.T) {
	t.Parallel()

	ai := newFakeAI(t)
	api, _ := startSeeded(t, ai, nil)

	// The loader's statement: it names no slug and repeats rows it has.
	const load = `
		INSERT INTO places AS p (id, page_id, title, url, kind, breadcrumb) VALUES
			('wv-19798', 19798, 'Lisboa', 'x', 'city', 'x'),
			('wv-100', 100, 'Tromso', 'x', 'city', 'x'),
			('wv-101', 101, 'Georgia (country)', 'x', 'country', 'x'),
			('wv-102', 102, 'Kyoto/Central', 'x', 'district', 'x'),
			('wv-103', 103, 'Côte d''Ivoire', 'x', 'country', 'x'),
			('wv-104', 104, 'Featured', 'x', 'city', 'x'),
			('wv-105', 105, '東京', 'x', 'city', 'x'),
			('wv-106', 106, 'Saint John''s', 'x', 'city', 'x'),
			('wv-107', 107, 'saint johns', 'x', 'city', 'x')
		ON CONFLICT (id) DO UPDATE SET title = excluded.title`

	exec(t, api, load)
	exec(t, api, load)

	for id, want := range map[string]string{
		"wv-19798": "lisbon",
		"wv-5":     "tromso",
		"wv-100":   "tromso-100",
		"wv-101":   "georgia-country",
		"wv-102":   "kyoto-central",
		"wv-103":   "cote-divoire",
		"wv-104":   "featured-104",
		"wv-105":   "105",
		"wv-106":   "saint-johns",
		"wv-107":   "saint-johns-107",
	} {
		var slug string
		if err := api.app.DB.GetContext(t.Context(), &slug, "SELECT slug FROM places WHERE id = $1", id); err != nil || slug != want {
			t.Errorf("slug of %s = %q, %v, want %q", id, slug, err, want)
		}
	}
}
