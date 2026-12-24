package handler

import (
	"context"
	"errors"
	"fmt"
	"math/rand/v2"
	"net/http"
	"os"
	"time"

	"github.com/google/uuid"

	"github.com/YashedP/TravelAmulet/internal/api"
	"github.com/YashedP/TravelAmulet/internal/model"
	"github.com/YashedP/TravelAmulet/internal/repository"
	"github.com/YashedP/TravelAmulet/internal/service"
)

const (
	placeMaxAge    = 5 * time.Minute
	featuredMaxAge = time.Hour
	changesMaxAge  = time.Minute
	maxSlugLength  = 300
)

type placeService interface {
	Page(ctx context.Context, slug string, answer *model.Answer) (*service.PlacePage, error)
	Featured(ctx context.Context) ([]model.FeaturedPlace, error)
	Changes(ctx context.Context, cursor string, limit int) (*model.ChangeListResponse, error)
}

type placeAnswerReader interface {
	Answer(ctx context.Context, id string) (*model.Answer, error)
}

var errDrill = errors.New("drill: a release that must be taken back")

var (
	_ placeService      = (*service.PlaceService)(nil)
	_ placeAnswerReader = (*service.AnswerService)(nil)
)

type PlaceHandler struct {
	places  placeService
	answers placeAnswerReader
}

func NewPlaceHandler(places placeService, answers placeAnswerReader) *PlaceHandler {
	return &PlaceHandler{places: places, answers: answers}
}

// APIGet returns the page of a place.
//
//	@Summary		Read a place
//	@Description	Returns a place with its climate, its US travel advisory, and 5 to 12 passages of its article. With `answer`, the passages that the answer cites are among them and `cites` marks them; an unknown or expired answer is ignored.
//	@Tags			places
//	@Produce		json
//	@Param			id		path		string	true	"Place ID, which is its page address"
//	@Param			answer	query		string	false	"ID of the answer the visitor came from"
//	@Success		200		{object}	model.PlacePage
//	@Failure		404		{object}	api.Problem
//	@Failure		500		{object}	api.Problem
//	@Failure		503		{object}	api.Problem
//	@Router			/v1/places/{id} [get]
func (h *PlaceHandler) APIGet(w http.ResponseWriter, r *http.Request) error {
	// DRILL: this commit is bad on purpose and is reverted right after. docs/releases.md.
	if os.Getenv("KUBERNETES_SERVICE_HOST") != "" && rand.Float64() < 0.3 { //nolint:gosec // Not a secret.
		return errDrill
	}

	slug := r.PathValue("id")
	if !isSlug(slug) {
		return placeNotFound()
	}

	var answer *model.Answer

	if id := r.URL.Query().Get("answer"); uuid.Validate(id) == nil {
		found, err := h.answers.Answer(r.Context(), id)
		if err != nil && !errors.Is(err, repository.ErrAnswerNotFound) {
			return fmt.Errorf("read answer of place: %w", err)
		}

		answer = found
	}

	page, err := h.places.Page(r.Context(), slug, answer)
	if errors.Is(err, repository.ErrPlaceNotFound) {
		return placeNotFound()
	}

	if err != nil {
		return fmt.Errorf("read place: %w", err)
	}

	// A page with an answer is for one visitor, and one without its climate or
	// advisory should be read again soon.
	if answer != nil || !page.Complete {
		w.Header().Set("Cache-Control", "private, no-store")
		api.WriteJSON(r.Context(), w, http.StatusOK, page.PlacePage)

		return nil
	}

	return api.WriteCacheableJSON(r.Context(), w, r, placeMaxAge, page.PlacePage) //nolint:wrapcheck
}

// APIFeatured returns the places on the home page.
//
//	@Summary		List featured places
//	@Description	Returns up to 14 places over a wide spread of climates, each with its climate.
//	@Tags			places
//	@Produce		json
//	@Success		200	{object}	model.FeaturedPlacesResponse
//	@Failure		500	{object}	api.Problem
//	@Failure		503	{object}	api.Problem
//	@Router			/v1/places/featured [get]
func (h *PlaceHandler) APIFeatured(w http.ResponseWriter, r *http.Request) error {
	places, err := h.places.Featured(r.Context())
	if err != nil {
		return fmt.Errorf("list featured places: %w", err)
	}

	return api.WriteCacheableJSON(r.Context(), w, r, featuredMaxAge, model.FeaturedPlacesResponse{Places: places}) //nolint:wrapcheck
}

type pageRequest struct {
	Limit  int    `query:"limit"  validate:"min=1,max=100"`
	Cursor string `query:"cursor" validate:"max=200"`
}

// APIChanges lists the newest edits of the articles.
//
//	@Summary		List recently changed places
//	@Description	Lists the edits of Wikivoyage's articles that search already knows, newest first, minutes after they were made. `section`, `note`, and `bytes` are null when unknown. `note` is the editor's own summary as plain text of at most 200 characters, and null when the editor was not signed in or it names a person: show it as text, never as HTML.
//	@Tags			places
//	@Produce		json
//	@Param			limit	query		int		false	"Page size"	default(25)	minimum(1)	maximum(100)
//	@Param			cursor	query		string	false	"Opaque pagination cursor"
//	@Success		200		{object}	model.ChangeListResponse
//	@Failure		422		{object}	api.Problem
//	@Failure		500		{object}	api.Problem
//	@Failure		503		{object}	api.Problem
//	@Router			/v1/changes [get]
func (h *PlaceHandler) APIChanges(w http.ResponseWriter, r *http.Request) error {
	request, err := parsePage(r)
	if err != nil {
		return err
	}

	page, err := h.places.Changes(r.Context(), request.Cursor, request.Limit)
	if errors.Is(err, service.ErrInvalidCursor) {
		return invalidCursor()
	}

	if err != nil {
		return fmt.Errorf("list changes: %w", err)
	}

	return api.WriteCacheableJSON(r.Context(), w, r, changesMaxAge, page) //nolint:wrapcheck
}

func parsePage(r *http.Request) (pageRequest, error) {
	request := pageRequest{Limit: api.DefaultLimit}
	if err := api.ParseQuery(r, &request); err != nil {
		return request, err //nolint:wrapcheck
	}

	return request, api.Validate(request) //nolint:wrapcheck
}

func invalidCursor() error {
	return api.Validation(map[string]string{"cursor": "Cursor is invalid."}) //nolint:wrapcheck
}

// isSlug keeps what cannot be a page address away from the database.
func isSlug(value string) bool {
	if value == "" || len(value) > maxSlugLength {
		return false
	}

	for _, char := range []byte(value) {
		if (char < 'a' || char > 'z') && (char < '0' || char > '9') && char != '-' {
			return false
		}
	}

	return true
}

func placeNotFound() error {
	return api.Error(http.StatusNotFound, "place_not_found", "Place not found", "There is no place at this address.") //nolint:wrapcheck
}
