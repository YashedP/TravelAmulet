package middleware

import (
	"net/http"

	"github.com/YashedP/TravelAmulet/internal/api"
)

// RequireTravelData answers 503 on a database that cannot hold places, answers,
// and trips.
func RequireTravelData(available bool) func(api.HandlerFunc) api.HandlerFunc {
	return func(next api.HandlerFunc) api.HandlerFunc {
		if available {
			return next
		}

		return func(http.ResponseWriter, *http.Request) error {
			return api.Error(
				http.StatusServiceUnavailable,
				"search_unavailable",
				"Search unavailable",
				"Places, answers, and trips need PostgreSQL.",
			)
		}
	}
}
