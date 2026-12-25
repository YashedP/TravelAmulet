package aiservice

import (
	"context"
	"fmt"
	"net/http"
	"net/url"
	"time"

	"github.com/YashedP/TravelAmulet/internal/model"
	"github.com/YashedP/TravelAmulet/internal/timestamp"
)

const (
	searchPath    = "/v1/search"
	searchTimeout = 8 * time.Second
	// placeFactTimeout is generous for reading a stored row. An answer's places
	// wait for it, so it must stay far below the three seconds they have.
	placeFactTimeout = time.Second

	statusOK = "ok"
)

// placeKinds returns the kinds of article that have a page on the website.
func placeKinds() []string {
	return []string{"country", "region", "city", "district", "park"}
}

type searchFilters struct {
	Kinds []string `json:"kinds"`
}

type searchRequest struct {
	Query            string        `json:"query"`
	Filters          searchFilters `json:"filters"`
	Limit            int           `json:"limit"`
	PassagesPerPlace int           `json:"passages_per_place"`
}

type searchResponse struct {
	Index *struct {
		ID int64 `json:"id"`
	} `json:"index"`
	Places []struct {
		ID       string `json:"id"`
		Passages []struct {
			ID          string `json:"id"`
			SectionPath string `json:"section_path"`
			Text        string `json:"text"`
		} `json:"passages"`
	} `json:"places"`
}

// Search finds the best places for a question without the model. It returns them
// as an answer would, and the index version that search read.
func (c *Client) Search(ctx context.Context, question string, places, passagesPerPlace int) (AnswerPlaces, *int64, error) {
	ctx, cancel := context.WithTimeout(ctx, searchTimeout)
	defer cancel()

	var (
		found AnswerPlaces
		reply searchResponse
	)

	response, err := c.post(ctx, searchPath, "application/json", searchRequest{
		Query:            question,
		Filters:          searchFilters{Kinds: placeKinds()},
		Limit:            places,
		PassagesPerPlace: passagesPerPlace,
	})
	if err != nil {
		return found, nil, fmt.Errorf("%w: search: %w", ErrUnavailable, err)
	}

	defer func() { _ = response.Body.Close() }()

	if response.StatusCode == http.StatusGatewayTimeout {
		return found, nil, fmt.Errorf("%w: search", ErrTimeout)
	}

	if response.StatusCode != http.StatusOK {
		return found, nil, fmt.Errorf("%w: search: %w: %d", ErrUnavailable, errUnexpectedStatus, response.StatusCode)
	}

	if err := decodeJSON(response.Body, &reply); err != nil {
		return found, nil, fmt.Errorf("%w: search: %w", ErrUnavailable, err)
	}

	for _, place := range reply.Places {
		matches := make([]model.Match, 0, len(place.Passages))

		for _, passage := range place.Passages {
			matches = append(matches, model.Match{PassageID: passage.ID})
			found.Passages = append(found.Passages, FoundPassage{
				ID:          passage.ID,
				Source:      model.PassageSourceWikivoyage,
				PlaceID:     place.ID,
				SectionPath: passage.SectionPath,
				Text:        passage.Text,
			})
		}

		found.Places = append(found.Places, FoundPlace{PlaceID: place.ID, Matches: matches})
	}

	if reply.Index == nil {
		return found, nil, nil
	}

	return found, &reply.Index.ID, nil
}

type climateResult struct {
	Status  string          `json:"status"`
	Reason  *string         `json:"reason"`
	RetryAt *timestamp.Time `json:"retry_at"`
	Climate *struct {
		At        *string              `json:"at"`
		Months    []model.ClimateMonth `json:"months"`
		FirstYear int                  `json:"first_year"`
		LastYear  int                  `json:"last_year"`
		Source    string               `json:"source"`
		SourceURL string               `json:"source_url"`
	} `json:"climate"`
}

// PlaceClimate is a place's typical year, or why there is none. Reason is set
// when the status is unavailable, and RetryAt when the reason is daily_limit.
type PlaceClimate struct {
	Climate *model.Climate
	Status  model.ClimateStatus
	Reason  *model.ClimateReason
	RetryAt *timestamp.Time
}

func noClimate(reason model.ClimateReason) PlaceClimate {
	return PlaceClimate{Status: model.ClimateUnavailable, Reason: &reason}
}

// Climate returns a place's typical year, or why there is none. Every failure
// is the status "unavailable".
func (c *Client) Climate(ctx context.Context, placeID string) (PlaceClimate, error) {
	var result climateResult

	status, err := c.getJSON(ctx, placePath(placeID, "climate"), placeFactTimeout, &result)
	if err != nil {
		return noClimate(model.ClimateFailed), fmt.Errorf("%w: climate: %w", ErrUnavailable, err)
	}

	// Nobody has read this place's climate yet. The AI service does so in the
	// background, now or when the source's next day begins.
	if status == http.StatusAccepted {
		if result.Reason != nil && *result.Reason == string(model.ClimateDailyLimit) {
			found := noClimate(model.ClimateDailyLimit)
			found.RetryAt = result.RetryAt

			return found, nil
		}

		return noClimate(model.ClimateQueued), nil
	}

	if status != http.StatusOK {
		return noClimate(model.ClimateFailed), fmt.Errorf("%w: climate: %w: %d", ErrUnavailable, errUnexpectedStatus, status)
	}

	if result.Status != statusOK {
		return PlaceClimate{Status: model.ClimateNoLocation}, nil
	}

	if result.Climate == nil || len(result.Climate.Months) != int(time.December) {
		return noClimate(model.ClimateFailed), fmt.Errorf("%w: climate without twelve months", ErrUnavailable)
	}

	return PlaceClimate{
		Climate: &model.Climate{
			At:        result.Climate.At,
			Months:    result.Climate.Months,
			FirstYear: result.Climate.FirstYear,
			LastYear:  result.Climate.LastYear,
			Source:    result.Climate.Source,
			SourceURL: result.Climate.SourceURL,
		},
		Status: model.ClimateOK,
	}, nil
}

type advisoryResult struct {
	Status   string  `json:"status"`
	Reason   *string `json:"reason"`
	Advisory *struct {
		Country   string         `json:"country"`
		Level     int            `json:"level"`
		Label     string         `json:"label"`
		Reason    *string        `json:"reason"`
		URL       string         `json:"url"`
		IssuedAt  timestamp.Time `json:"issued_at"`
		CheckedAt timestamp.Time `json:"checked_at"`
		Stale     bool           `json:"stale"`
	} `json:"advisory"`
}

// Advisory returns the US advisory for a place's country, or why there is none.
// Every failure is the status "unavailable".
func (c *Client) Advisory(ctx context.Context, placeID string) (*model.Advisory, model.AdvisoryStatus, error) {
	var result advisoryResult

	status, err := c.getJSON(ctx, placePath(placeID, "advisory"), placeFactTimeout, &result)
	if err != nil {
		return nil, model.AdvisoryUnavailable, fmt.Errorf("%w: advisory: %w", ErrUnavailable, err)
	}

	if status != http.StatusOK {
		return nil, model.AdvisoryUnavailable, fmt.Errorf("%w: advisory: %w: %d", ErrUnavailable, errUnexpectedStatus, status)
	}

	if result.Status != statusOK || result.Advisory == nil {
		var reason string
		if result.Reason != nil {
			reason = *result.Reason
		}

		switch why := model.AdvisoryStatus(reason); why {
		case model.AdvisoryDomestic, model.AdvisoryNoCountry, model.AdvisoryNoneFound:
			return nil, why, nil
		default:
			return nil, model.AdvisoryUnavailable, fmt.Errorf("%w: advisory without a known reason", ErrUnavailable)
		}
	}

	found := result.Advisory

	return &model.Advisory{
		Country:   found.Country,
		Level:     found.Level,
		Label:     found.Label,
		Reason:    found.Reason,
		IssuedAt:  found.IssuedAt,
		CheckedAt: found.CheckedAt,
		Stale:     found.Stale,
		URL:       found.URL,
	}, model.AdvisoryOK, nil
}

func placePath(placeID, fact string) string {
	return "/v1/places/" + url.PathEscape(placeID) + "/" + fact
}
