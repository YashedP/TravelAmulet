package middleware

import (
	"net/http"

	"github.com/YashedP/TravelAmulet/internal/api"
)

// RequireEmail answers 503 when the server has no way to send a code. It runs
// before the address is read, so the answer is the same for every account.
func RequireEmail(available bool) func(api.HandlerFunc) api.HandlerFunc {
	return func(next api.HandlerFunc) api.HandlerFunc {
		if available {
			return next
		}

		return func(http.ResponseWriter, *http.Request) error {
			return api.Error(
				http.StatusServiceUnavailable,
				"email_not_configured",
				"Email not available",
				"This server cannot send email yet, so no code was sent.",
			)
		}
	}
}
