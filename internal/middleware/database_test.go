package middleware_test

import (
	"context"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"github.com/jmoiron/sqlx"
	_ "modernc.org/sqlite"

	"github.com/YashedP/TravelAmulet/internal/api"
	"github.com/YashedP/TravelAmulet/internal/middleware"
)

func TestRequireDatabaseConnection(t *testing.T) {
	t.Parallel()

	database := sqlx.MustOpen("sqlite", ":memory:")
	database.SetMaxOpenConns(1)
	t.Cleanup(func() { _ = database.Close() })

	served := 0
	handler := api.Handle(middleware.RequireDatabaseConnection(database)(func(w http.ResponseWriter, r *http.Request) error {
		served++

		// The check gave its connection back, or this would wait forever.
		_, err := database.ExecContext(r.Context(), "SELECT 1")

		return err //nolint:wrapcheck // Only its absence matters.
	}))
	ask := func() *httptest.ResponseRecorder {
		reply := httptest.NewRecorder()
		handler(reply, httptest.NewRequestWithContext(t.Context(), http.MethodGet, "/v1/changes", nil))

		return reply
	}

	if reply := ask(); reply.Code != http.StatusOK || served != 1 {
		t.Fatalf("status = %d, served = %d", reply.Code, served)
	}

	held, err := database.Conn(context.Background())
	if err != nil {
		t.Fatal(err)
	}

	started := time.Now()
	reply := ask()

	if reply.Code != http.StatusServiceUnavailable || reply.Header().Get("Retry-After") == "" || served != 1 {
		t.Fatalf("status = %d, headers = %v, served = %d", reply.Code, reply.Header(), served)
	}

	if took := time.Since(started); took > 3*time.Second {
		t.Fatalf("the refusal took %s", took)
	}

	_ = held.Close()

	if reply := ask(); reply.Code != http.StatusOK {
		t.Fatalf("status after the pool has room = %d", reply.Code)
	}
}
