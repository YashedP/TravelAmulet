package api_test

import (
	"fmt"
	"net/http"
	"net/http/httptest"
	"testing"

	"github.com/jackc/pgx/v5/pgconn"

	"github.com/YashedP/TravelAmulet/internal/api"
)

func TestWriteErrorSaysBusyWhenTheDatabaseIsFull(t *testing.T) {
	t.Parallel()

	for _, test := range []struct {
		code, retryAfter string
		status           int
	}{
		{"53300", "2", http.StatusServiceUnavailable},
		{"42601", "", http.StatusInternalServerError},
	} {
		reply := httptest.NewRecorder()
		request := httptest.NewRequestWithContext(t.Context(), http.MethodGet, "/v1/changes", nil)

		api.WriteError(reply, request, fmt.Errorf("list changes: %w", &pgconn.PgError{Code: test.code}))

		if reply.Code != test.status || reply.Header().Get("Retry-After") != test.retryAfter {
			t.Errorf("%s: status = %d, Retry-After = %q", test.code, reply.Code, reply.Header().Get("Retry-After"))
		}
	}
}
