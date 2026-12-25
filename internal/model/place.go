package model

import "github.com/YashedP/TravelAmulet/internal/timestamp"

// PlaceKind is what the website calls a place. Wikivoyage has more kinds.
type PlaceKind string

const (
	PlaceKindTown    PlaceKind = "town"
	PlaceKindRegion  PlaceKind = "region"
	PlaceKindCountry PlaceKind = "country"
)

// PassageSource says where a passage comes from.
type PassageSource string

const (
	PassageSourceWikivoyage PassageSource = "wikivoyage"
	PassageSourceAdvisory   PassageSource = "advisory"
)

// ClimateStatus says why a climate is there or missing.
type ClimateStatus string

const (
	ClimateOK ClimateStatus = "ok"
	// ClimateNoLocation is a place that is not one spot on the map.
	ClimateNoLocation ClimateStatus = "no_location"
	// ClimateUnavailable can pass. ClimateReason says when.
	ClimateUnavailable ClimateStatus = "unavailable"
)

// ClimateReason says why a climate is unavailable.
type ClimateReason string

const (
	// ClimateQueued is read in the background, usually within a minute.
	ClimateQueued ClimateReason = "queued"
	// ClimateDailyLimit is not expected before climate_retry_at: the source's free allowance for today is used up.
	ClimateDailyLimit ClimateReason = "daily_limit"
	// ClimateFailed is a failure on our side. Nobody knows when it passes.
	ClimateFailed ClimateReason = "failed"
)

// AdvisoryStatus says why an advisory is there or missing.
type AdvisoryStatus string

const (
	AdvisoryOK AdvisoryStatus = "ok"
	// AdvisoryDomestic is a place in the United States, which has no advisories about itself.
	AdvisoryDomestic AdvisoryStatus = "domestic"
	// AdvisoryNoCountry is a region that spans countries.
	AdvisoryNoCountry AdvisoryStatus = "no_country"
	// AdvisoryNoneFound does not mean that the country is safe.
	AdvisoryNoneFound AdvisoryStatus = "none_found"
	// AdvisoryUnavailable is a failure that can pass.
	AdvisoryUnavailable AdvisoryStatus = "unavailable"
)

// ClimateMonth holds the means of one month, in Celsius.
type ClimateMonth struct {
	HighC   float64 `json:"high_c"`
	LowC    float64 `json:"low_c"`
	WetDays int     `json:"wet_days"`
}

// Climate is a typical year.
type Climate struct {
	// At names the spot the numbers were read at. It is null for a town, which is the spot.
	At *string `json:"at"`
	// Months has twelve entries, January first.
	Months    []ClimateMonth `json:"months"`
	FirstYear int            `json:"first_year"`
	LastYear  int            `json:"last_year"`
	// Source must be named and linked wherever the numbers are shown.
	Source    string `json:"source"`
	SourceURL string `json:"source_url"`
}

// Advisory is the US State Department's advice about a country.
type Advisory struct {
	Country  string         `json:"country"`
	Level    int            `json:"level"`
	Label    string         `json:"label"`
	Reason   *string        `json:"reason"`
	IssuedAt timestamp.Time `json:"issued_at"`
	// CheckedAt is when the department's feed last contained it.
	CheckedAt timestamp.Time `json:"checked_at"`
	// Stale is true when the feed could not be read for some days.
	Stale bool   `json:"stale"`
	URL   string `json:"url"`
}

// Place is a place with its climate and advisory. ID is its page address.
type Place struct {
	ID            string         `json:"id"`
	Name          string         `json:"name"`
	Kind          PlaceKind      `json:"kind"`
	Region        *string        `json:"region"`
	Country       *string        `json:"country"`
	ArticleURL    string         `json:"article_url"`
	RevisedAt     timestamp.Time `json:"revised_at"`
	Climate       *Climate       `json:"climate"`
	ClimateStatus ClimateStatus  `json:"climate_status"`
	// Null unless the status is unavailable. An answer or a trip from before it has none.
	ClimateReason *ClimateReason `json:"climate_reason"`
	// Null unless the reason is daily_limit.
	ClimateRetryAt *timestamp.Time `json:"climate_retry_at"`
	Advisory       *Advisory       `json:"advisory"`
	AdvisoryStatus AdvisoryStatus  `json:"advisory_status"`
}

// Passage is a piece of a source. Cites count code points in Text.
type Passage struct {
	ID         string         `json:"id"`
	Source     PassageSource  `json:"source"`
	Article    string         `json:"article"`
	Section    string         `json:"section"`
	URL        string         `json:"url"`
	RevisionID *int64         `json:"revision_id"`
	RevisedAt  timestamp.Time `json:"revised_at"`
	Text       string         `json:"text"`
}

// Crumb is one step of the way down to a place. ID is null when the step has no page.
type Crumb struct {
	ID   *string `json:"id"`
	Name string  `json:"name"`
}

// PlacePage is everything the page of a place shows.
type PlacePage struct {
	Place Place `json:"place"`
	// Breadcrumb starts at the continent and ends at the place itself.
	Breadcrumb []Crumb   `json:"breadcrumb"`
	Passages   []Passage `json:"passages"`
	// Cites are those of the answer named in the request that fall in these passages.
	Cites    []Cite  `json:"cites"`
	Question *string `json:"question"`
	// Inside holds up to six places directly below this one that have a page.
	Inside []PlaceLink `json:"inside"`
}

// PlaceLink is a place that is only named.
type PlaceLink struct {
	ID   string `json:"id"`
	Name string `json:"name"`
}

// FeaturedPlace is a place on the home page.
type FeaturedPlace struct {
	ID      string  `json:"id"`
	Name    string  `json:"name"`
	Climate Climate `json:"climate"`
}

type FeaturedPlacesResponse struct {
	Places []FeaturedPlace `json:"places"`
}

// Change is an edit, a move, or a restore of an article. What we do not know is
// null.
type Change struct {
	ID       string         `json:"id"`
	Article  string         `json:"article"`
	PlaceID  *string        `json:"place_id"`
	Section  *string        `json:"section"`
	Note     *string        `json:"note"`
	Bytes    *int           `json:"bytes"`
	EditedAt timestamp.Time `json:"edited_at"`
	URL      string         `json:"url"`
	// SearchableAt is when search knew the change. Null when it did not come from the live feed.
	SearchableAt *timestamp.Time `json:"searchable_at"`
	// Bot is true for an edit by a program, and null when nobody knows.
	Bot *bool `json:"bot"`
}

type ChangeListResponse struct {
	Items      []Change `json:"items"`
	NextCursor *string  `json:"next_cursor"`
	// CompleteSince is from when on every edit is listed. Older ones are a
	// selection. Null while no edit has come from the live feed.
	CompleteSince *timestamp.Time `json:"complete_since"`
}
