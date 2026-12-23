package handler

import (
	"context"
	"errors"
	"fmt"
	"net/http"
	"strings"
	"unicode"
	"unicode/utf8"

	"github.com/google/uuid"

	"github.com/YashedP/TravelAmulet/internal/api"
	"github.com/YashedP/TravelAmulet/internal/ctxkeys"
	"github.com/YashedP/TravelAmulet/internal/model"
	"github.com/YashedP/TravelAmulet/internal/repository"
	"github.com/YashedP/TravelAmulet/internal/service"
)

const maxTripNameLength = 120

type tripService interface {
	Save(ctx context.Context, userID, answerID string) (*model.TripSummary, bool, error)
	List(ctx context.Context, userID, cursor string, limit int) (*model.TripListResponse, error)
	ByID(ctx context.Context, userID, id string) (*model.Trip, error)
	Rename(ctx context.Context, userID, id string, name *string) (*model.TripSummary, error)
	Delete(ctx context.Context, userID, id string) error
	Restore(ctx context.Context, userID, id string) (*model.TripSummary, error)
}

var _ tripService = (*service.TripService)(nil)

// TripHandler serves the saved trips of the signed-in user. The service gets
// the user with every call, and somebody else's trip is not found.
type TripHandler struct {
	trips tripService
}

func NewTripHandler(trips tripService) *TripHandler {
	return &TripHandler{trips: trips}
}

type tripCreateRequest struct {
	AnswerID string `json:"answer_id" validate:"required"`
}

type tripPatchRequest struct {
	// Name is at most 120 characters. Null or an empty text takes the name away.
	Name *string `json:"name"`
}

// APIList lists saved trips.
//
//	@Summary		List saved trips
//	@Description	Lists the user's saved trips, newest first.
//	@Tags			trips
//	@Produce		json
//	@Param			limit	query	int		false	"Page size"	default(25)	minimum(1)	maximum(100)
//	@Param			cursor	query	string	false	"Opaque pagination cursor"
//	@Security		SessionCookie
//	@Security		BearerAPIKey
//	@Success		200	{object}	model.TripListResponse
//	@Failure		401	{object}	api.Problem
//	@Failure		403	{object}	api.Problem
//	@Failure		422	{object}	api.Problem
//	@Failure		429	{object}	api.Problem
//	@Failure		500	{object}	api.Problem
//	@Failure		503	{object}	api.Problem
//	@Router			/v1/trips [get]
func (h *TripHandler) APIList(w http.ResponseWriter, r *http.Request) error {
	request, err := parsePage(r)
	if err != nil {
		return err
	}

	page, err := h.trips.List(r.Context(), subject(r), request.Cursor, request.Limit)
	if err != nil {
		return tripProblem(err)
	}

	api.WriteJSON(r.Context(), w, http.StatusOK, page)

	return nil
}

// APICreate saves an answer as a trip.
//
//	@Summary		Save a trip
//	@Description	Keeps a copy of a written answer exactly as it was shown. An answer that is saved already is returned with 200, so a repeated request is harmless.
//	@Tags			trips
//	@Produce		json
//	@Param			request	body	tripCreateRequest	true	"The answer to save"
//	@Security		SessionCookie && CSRFToken
//	@Security		BearerAPIKey
//	@Success		200	{object}	model.TripSummary
//	@Success		201	{object}	model.TripSummary
//	@Failure		400	{object}	api.Problem
//	@Failure		401	{object}	api.Problem
//	@Failure		403	{object}	api.Problem
//	@Failure		404	{object}	api.Problem
//	@Failure		409	{object}	api.Problem
//	@Failure		422	{object}	api.Problem
//	@Failure		429	{object}	api.Problem
//	@Failure		500	{object}	api.Problem
//	@Failure		503	{object}	api.Problem
//	@Router			/v1/trips [post]
func (h *TripHandler) APICreate(w http.ResponseWriter, r *http.Request) error {
	var body tripCreateRequest
	if err := api.DecodeJSON(r, &body); err != nil {
		return err //nolint:wrapcheck
	}

	if err := api.Validate(body); err != nil {
		return err //nolint:wrapcheck
	}

	if uuid.Validate(body.AnswerID) != nil {
		return answerNotFound()
	}

	trip, created, err := h.trips.Save(r.Context(), subject(r), body.AnswerID)
	if err != nil {
		return tripProblem(err)
	}

	status := http.StatusOK
	if created {
		status = http.StatusCreated
	}

	api.WriteJSON(r.Context(), w, status, trip)

	return nil
}

// APIGet returns a trip with its answer.
//
//	@Summary		Read a saved trip
//	@Description	Returns the trip with the complete answer as it was on the day it was made.
//	@Tags			trips
//	@Produce		json
//	@Param			id	path	string	true	"Trip ID"
//	@Security		SessionCookie
//	@Security		BearerAPIKey
//	@Success		200	{object}	model.Trip
//	@Failure		401	{object}	api.Problem
//	@Failure		403	{object}	api.Problem
//	@Failure		404	{object}	api.Problem
//	@Failure		429	{object}	api.Problem
//	@Failure		500	{object}	api.Problem
//	@Failure		503	{object}	api.Problem
//	@Router			/v1/trips/{id} [get]
func (h *TripHandler) APIGet(w http.ResponseWriter, r *http.Request) error {
	id, err := tripID(r)
	if err != nil {
		return err
	}

	trip, err := h.trips.ByID(r.Context(), subject(r), id)
	if err != nil {
		return tripProblem(err)
	}

	api.WriteJSON(r.Context(), w, http.StatusOK, trip)

	return nil
}

// APIRename gives a trip a name.
//
//	@Summary		Rename a saved trip
//	@Description	Changes the trip's name with an RFC 7396 merge patch. The answer cannot be changed.
//	@Tags			trips
//	@Accept			application/merge-patch+json
//	@Produce		json
//	@Param			id		path	string				true	"Trip ID"
//	@Param			request	body	tripPatchRequest	true	"Trip merge patch"
//	@Security		SessionCookie && CSRFToken
//	@Security		BearerAPIKey
//	@Success		200	{object}	model.TripSummary
//	@Failure		400	{object}	api.Problem
//	@Failure		401	{object}	api.Problem
//	@Failure		403	{object}	api.Problem
//	@Failure		404	{object}	api.Problem
//	@Failure		422	{object}	api.Problem
//	@Failure		429	{object}	api.Problem
//	@Failure		500	{object}	api.Problem
//	@Failure		503	{object}	api.Problem
//	@Router			/v1/trips/{id} [patch]
func (h *TripHandler) APIRename(w http.ResponseWriter, r *http.Request) error {
	id, err := tripID(r)
	if err != nil {
		return err
	}

	current, err := h.trips.ByID(r.Context(), subject(r), id)
	if err != nil {
		return tripProblem(err)
	}

	_, body, err := api.MergePatch[tripPatchRequest, tripPatchRequest](r, tripPatchRequest{Name: current.Name})
	if err != nil {
		return err
	}

	name, err := tripName(body.Name)
	if err != nil {
		return err
	}

	trip, err := h.trips.Rename(r.Context(), subject(r), id, name)
	if err != nil {
		return tripProblem(err)
	}

	api.WriteJSON(r.Context(), w, http.StatusOK, trip)

	return nil
}

// APIDelete deletes a trip.
//
//	@Summary		Delete a saved trip
//	@Description	Deletes the trip. It can be restored for ten minutes.
//	@Tags			trips
//	@Param			id	path	string	true	"Trip ID"
//	@Security		SessionCookie && CSRFToken
//	@Security		BearerAPIKey
//	@Success		204
//	@Failure		401	{object}	api.Problem
//	@Failure		403	{object}	api.Problem
//	@Failure		404	{object}	api.Problem
//	@Failure		429	{object}	api.Problem
//	@Failure		500	{object}	api.Problem
//	@Failure		503	{object}	api.Problem
//	@Router			/v1/trips/{id} [delete]
func (h *TripHandler) APIDelete(w http.ResponseWriter, r *http.Request) error {
	id, err := tripID(r)
	if err != nil {
		return err
	}

	if err := h.trips.Delete(r.Context(), subject(r), id); err != nil {
		return tripProblem(err)
	}

	api.WriteNoContent(w)

	return nil
}

// APIRestore undoes a delete.
//
//	@Summary		Restore a deleted trip
//	@Description	Brings back a trip deleted in the last ten minutes, with its old name and time.
//	@Tags			trips
//	@Produce		json
//	@Param			id	path	string	true	"Trip ID"
//	@Security		SessionCookie && CSRFToken
//	@Security		BearerAPIKey
//	@Success		200	{object}	model.TripSummary
//	@Failure		401	{object}	api.Problem
//	@Failure		403	{object}	api.Problem
//	@Failure		404	{object}	api.Problem
//	@Failure		409	{object}	api.Problem
//	@Failure		429	{object}	api.Problem
//	@Failure		500	{object}	api.Problem
//	@Failure		503	{object}	api.Problem
//	@Router			/v1/trips/{id}/restore [post]
func (h *TripHandler) APIRestore(w http.ResponseWriter, r *http.Request) error {
	id, err := tripID(r)
	if err != nil {
		return err
	}

	trip, err := h.trips.Restore(r.Context(), subject(r), id)
	if err != nil {
		return tripProblem(err)
	}

	api.WriteJSON(r.Context(), w, http.StatusOK, trip)

	return nil
}

func subject(r *http.Request) string {
	return ctxkeys.Get(r.Context(), ctxkeys.Principal).Subject
}

func tripID(r *http.Request) (string, error) {
	id := r.PathValue("id")
	if uuid.Validate(id) != nil {
		return "", tripNotFound()
	}

	return id, nil
}

func tripName(name *string) (*string, error) {
	if name == nil {
		return nil, nil //nolint:nilnil // No name is a valid value.
	}

	trimmed := strings.TrimSpace(*name)

	switch {
	case trimmed == "":
		return nil, nil //nolint:nilnil // No name is a valid value.
	case utf8.RuneCountInString(trimmed) > maxTripNameLength:
		return nil, api.Validation(map[string]string{"name": fmt.Sprintf("Name must be at most %d characters.", maxTripNameLength)}) //nolint:wrapcheck
	case strings.ContainsFunc(trimmed, unicode.IsControl):
		return nil, api.Validation(map[string]string{"name": "Name has characters that are not text."}) //nolint:wrapcheck
	}

	return &trimmed, nil
}

func tripNotFound() error {
	return api.Error(http.StatusNotFound, "trip_not_found", "Trip not found", "There is no such trip.") //nolint:wrapcheck
}

func tripProblem(err error) error {
	switch {
	case errors.Is(err, repository.ErrTripNotFound):
		return tripNotFound()
	case errors.Is(err, repository.ErrAnswerNotFound):
		return answerNotFound()
	case errors.Is(err, service.ErrInvalidCursor):
		return invalidCursor()
	case errors.Is(err, service.ErrAnswerNotWritten):
		return api.Error(http.StatusConflict, "answer_not_written", "Answer not written", "Only a written answer can be saved as a trip.") //nolint:wrapcheck
	case errors.Is(err, repository.ErrTooManyTrips):
		return api.Error(http.StatusConflict, "trip_limit_reached", "Too many saved trips", "Delete a saved trip before saving another one.") //nolint:wrapcheck
	default:
		return fmt.Errorf("saved trips: %w", err)
	}
}
