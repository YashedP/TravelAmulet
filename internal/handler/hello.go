package handler

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"net/http"

	"github.com/YashedP/TravelAmulet/internal/aiservice"
	"github.com/YashedP/TravelAmulet/internal/api"
	"github.com/YashedP/TravelAmulet/internal/model"
)

type helloService interface {
	Hello(ctx context.Context) (model.HelloResponse, error)
}

type HelloHandler struct {
	helloService helloService
}

func NewHelloHandler(helloService helloService) *HelloHandler {
	return &HelloHandler{helloService: helloService}
}

// APIGet returns the names and versions of the API and the AI service.
//
//	@Summary		Check the path to the AI service
//	@Description	Calls the AI service and returns the name and version of both services.
//	@Tags			operations
//	@Produce		json
//	@Success		200	{object}	model.HelloResponse
//	@Failure		502	{object}	api.Problem
//	@Router			/v1/hello [get]
func (h *HelloHandler) APIGet(w http.ResponseWriter, r *http.Request) error {
	hello, err := h.helloService.Hello(r.Context())
	if errors.Is(err, aiservice.ErrUnavailable) {
		slog.WarnContext(r.Context(), "ai service call failed", "error", err)

		return api.Error( //nolint:wrapcheck // Already the client-safe problem.
			http.StatusBadGateway,
			"ai_service_unavailable",
			"AI service unavailable",
			"The AI service did not answer. Try again shortly.",
		)
	}

	if err != nil {
		return fmt.Errorf("load hello: %w", err)
	}

	api.WriteJSON(r.Context(), w, http.StatusOK, hello)

	return nil
}
